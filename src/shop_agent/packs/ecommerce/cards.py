"""电商卡片：字段白名单 + 归一化。

只暴露前端真正需要的字段，避免把 MCP 返回的整包数据塞进事件流。
"""
from __future__ import annotations

from typing import Any

PRODUCT_CARD = {
    "type": "object",
    "properties": {
        "sku_id": {"type": "integer"},
        "product_id": {"type": "integer"},
        "seller_id": {"type": "integer"},
        "title": {"type": "string"},
        "image": {"type": "string"},
        "price_yuan": {"type": "string"},
        "original_price_yuan": {"type": "string"},
        "shop_name": {"type": "string"},
        "purchase_mode": {"type": "string", "enum": ["direct", "redirect"]},
        "buy_url": {"type": "string"},
        "buy_platform": {"type": "string"},
    },
    "required": ["sku_id", "title"],
}

CART_CARD = {"type": "object", "properties": {"items": {"type": "array"}, "total_yuan": {"type": "string"}}}
ORDERS_CARD = {"type": "object", "properties": {"batches": {"type": "array"}}}


def _pick(data: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, "", []):
            return value
    return None


def to_product_card(item: dict[str, Any]) -> dict[str, Any] | None:
    """把一条 MCP 商品结果收敛成前端卡片白名单。

    兼容两种输入：
    1. SKU 直传：顶层含 sku_id / price_yuan（旧 product_search 返回）
    2. SPU 结构：顶层含 id（SPU）/ skus[] 子列表 / matched_sku_ids / main_images
       （product_lookup(product_ids|sku_ids) 返回的格式）
    """
    sku_id = _pick(item, "sku_id", "skuId", "id")
    title = _pick(item, "title", "product_title", "name")
    if not sku_id or not title:
        return None

    # 识别 SPU 结构：有 skus 子列表 + matched_sku_ids
    spu_skus = item.get("skus") if isinstance(item.get("skus"), list) else []
    matched_ids = item.get("matched_sku_ids") if isinstance(item.get("matched_sku_ids"), list) else []

    # 从 skus 子列表里找到本轮命中的那个 SKU
    matched_sku: dict[str, Any] | None = None
    if spu_skus:
        target_id = matched_ids[0] if matched_ids else None
        if target_id is not None:
            for s in spu_skus:
                if isinstance(s, dict) and s.get("id") == target_id:
                    matched_sku = s
                    break
        # 没命中到就取第一个 sku
        if matched_sku is None and isinstance(spu_skus[0], dict):
            matched_sku = spu_skus[0]

    # SPU 结构下，顶层 id 是 SPU id，真正的 sku_id 在 matched_sku.id
    if matched_sku is not None and matched_ids:
        sku_id = matched_ids[0]
    elif matched_sku is not None and spu_skus and not matched_ids:
        # product_detail(product_id=...) 没带 matched_sku_ids，用第一个 sku 的 id
        sku_id = matched_sku.get("id", sku_id)

    card = {
        "sku_id": int(sku_id),
        "title": str(title),
        "purchase_mode": str(_pick(item, "purchase_mode", "sale_mode") or "direct"),
    }

    # 图片：优先 main_images[0]（SPU 结构），其次 sku.image_url，最后顶层 image（SearchItem）
    main_images = item.get("main_images")
    if isinstance(main_images, list) and main_images:
        card["image"] = str(main_images[0])
    elif matched_sku and matched_sku.get("image_url"):
        card["image"] = str(matched_sku["image_url"])
    elif item.get("image"):
        card["image"] = str(item["image"])

    # 价格：优先从 matched_sku 取（SPU 结构），其次顶层（SKU 直传）
    price_source = matched_sku if matched_sku else item
    for field, keys in {
        "product_id": ("id",),  # SPU id
        "seller_id": ("seller_id",),
        "price_yuan": ("price_yuan", "effective_price_yuan", "list_price_yuan", "price"),
        "original_price_yuan": ("original_price_yuan", "list_price_yuan"),
        "shop_name": ("shop_name", "seller_name", "platform_shop_title"),
        "buy_url": ("buy_url", "platform_click_url"),
        "buy_platform": ("buy_platform", "platform"),
    }.items():
        value = _pick(price_source, *keys)
        if value is None:
            value = _pick(item, *keys)  # 兜底：顶层也找一遍
        if value is not None:
            card[field] = value if isinstance(value, int) else str(value)

    if card["purchase_mode"] not in ("direct", "redirect"):
        card["purchase_mode"] = "direct"
    return card
