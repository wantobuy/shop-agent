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
    sku_id = _pick(item, "sku_id", "skuId", "id")
    title = _pick(item, "title", "product_title", "name")
    if not sku_id or not title:
        return None
    card = {
        "sku_id": int(sku_id),
        "title": str(title),
        "purchase_mode": str(_pick(item, "purchase_mode", "sale_mode") or "direct"),
    }
    mapping = {
        "product_id": ("product_id",),
        "seller_id": ("seller_id",),
        "image": ("image", "product_image", "image_url", "sku_image_url"),
        "price_yuan": ("price_yuan", "effective_price_yuan", "list_price_yuan", "price"),
        "original_price_yuan": ("original_price_yuan", "list_price_yuan"),
        "shop_name": ("shop_name", "seller_name", "platform_shop_title"),
        "buy_url": ("buy_url", "platform_click_url"),
        "buy_platform": ("buy_platform", "platform"),
    }
    for field, keys in mapping.items():
        value = _pick(item, *keys)
        if value is not None:
            card[field] = value if isinstance(value, int) else str(value)
    if card["purchase_mode"] not in ("direct", "redirect"):
        card["purchase_mode"] = "direct"
    return card
