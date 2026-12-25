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


def product_blocks(items: list[dict[str, Any]], limit: int = 10) -> list[Block]:
    blocks: list[Block] = []
    seen_sku: set[int] = set()
    seen_goods: set[Any] = set()
    for item in items:
        card = to_product_card(item)
        if card is None or card["sku_id"] in seen_sku:
            continue
        # 同一商品（product_id）在目录里有多个 sku，只展示第一张；
        # 没有 product_id 时退化为 标题+价格，避免把不同商品误合
        goods = card.get("product_id") or (card["title"], card.get("price_yuan"))
        if goods in seen_goods:
            continue
        seen_sku.add(card["sku_id"])
        seen_goods.add(goods)
        actions = []
        # 外链成交商品一律不给加购入口：后端按 sale_mode 拒单，与 buy_url 是否存在无关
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
        blocks.append(
            Block(
                kind="card",
                card_type="product",
                data={**card, "actions": [a.__dict__ for a in actions]},
            )
        )
        if len(blocks) >= limit:
            break
    return blocks


def cart_block(cart: dict[str, Any]) -> Block:
    return Block(kind="card", card_type="cart", data=cart)


def orders_block(batches: list[dict[str, Any]]) -> Block:
    return Block(kind="card", card_type="orders", data={"batches": batches})
