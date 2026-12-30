"""渲染器：把工具结果收敛成 Block 列表。

原则：模型只解释，清单/金额只从结构化结果渲染，与卡片同源。
"""
from __future__ import annotations

from typing import Any, Iterator

from ...core.protocol import Action, Block
from .cards import to_product_card


def extract_products(value: Any) -> Iterator[dict[str, Any]]:
    """递归找出结果里的商品（兼容 products / items / 嵌套结构）。"""
    if isinstance(value, dict):
        for key in ("products", "items", "skus", "list"):
            items = value.get(key)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        yield item
                return
        for item in value.values():
            if isinstance(item, (dict, list)):
                yield from extract_products(item)
    elif isinstance(value, list):
        for item in value:
            yield from extract_products(item)


def product_blocks(
    items: list[dict[str, Any]],
    limit: int = 10,
    groups: list[list[dict[str, Any]]] | None = None,
) -> list[Block]:
    """渲染商品卡片。

    - 单组（无 groups）：简单取前 limit 个，去重。
    - 多组（groups 非空）：每组先取 1 个"代表"，再按组顺序混排填充，
      保证每个搜索类别至少有 1 件展示，不会被前面的组淹没。
    """
    blocks: list[Block] = []
    seen_sku: set[int] = set()
    seen_goods: set[Any] = set()

    def _make_card(item: dict[str, Any]) -> Block | None:
        card = to_product_card(item)
        if card is None or card["sku_id"] in seen_sku:
            return None
        goods = card.get("product_id") or (card["title"], card.get("price_yuan"))
        if goods in seen_goods:
            return None
        seen_sku.add(card["sku_id"])
        seen_goods.add(goods)
        actions = []
        if card.get("purchase_mode") == "redirect":
            actions.append(
                Action(
                    id="buy_external",
                    label="去购买",
                    kind="link",
                    payload={"url": card.get("buy_url"), "platform": card.get("buy_platform")},
                )
            )
        else:
            actions.append(
                Action(id="add_to_cart", label="加入购物车", payload={"sku_id": card["sku_id"]})
            )
        return Block(
            kind="card",
            card_type="product",
            data={**card, "actions": [a.__dict__ for a in actions]},
        )

    if groups is None:
        # 单组：简单取前 limit
        for item in items:
            b = _make_card(item)
            if b:
                blocks.append(b)
            if len(blocks) >= limit:
                break
        return blocks

    # 多组混排：每组先取 1 个代表，再按轮次填充
    # 每组取前 3 个候选，避免无限轮次
    group_candidates = [
        [it for it in g if it]
        for g in groups
        if g
    ]
    round_idx = 0
    while len(blocks) < limit and any(group_candidates):
        for gi, g in enumerate(group_candidates):
            if len(blocks) >= limit:
                break
            if round_idx >= len(g):
                continue
            item = g[round_idx]
            b = _make_card(item)
            if b:
                blocks.append(b)
        round_idx += 1

    return blocks


def cart_block(cart: dict[str, Any]) -> Block:
    """把 MCP cart 结果转成前端 CartCard 能读的字段名。

    后端 CartItemView 用 product_title/product_image，
    前端 CartRow 读 title/image —— 这里统一映射。
    """
    items = cart.get("items") or []
    for it in items:
        if "title" not in it and it.get("product_title"):
            it["title"] = it["product_title"]
        if "image" not in it:
            it["image"] = it.get("product_image") or it.get("sku_image_url")
    return Block(kind="card", card_type="cart", data=cart)


def orders_block(batches: list[dict[str, Any]]) -> Block:
    return Block(kind="card", card_type="orders", data={"batches": batches})
