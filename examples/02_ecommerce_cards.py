"""L2 电商示例：MCP 工具 + 商品卡片（含外链商品）。

无配置时使用本地假数据 + 脚本模型，直接观察卡片事件：
    PYTHONPATH=./src python examples/02_ecommerce_cards.py

接官方 MCP（推荐先 cp examples/.env.example examples/.env 并填 Key）：
    PYTHONPATH=./src python examples/02_ecommerce_cards.py "帮我找抽纸"
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys

from _env import ThinkingPrinter, describe, llm_config, load_env, mcp_spec

from shop_agent import (
    BlockEvent,
    ErrorEvent,
    FunctionToolSource,
    MCPToolSource,
    ShopAgent,
    TextDelta,
    Thinking,
    ToolEnd,
    tool,
)
from shop_agent.packs.ecommerce import EcommercePack

MOCK_PRODUCTS = [
    {
        "sku_id": 54457,
        "product_id": 57465,
        "seller_id": 1001,
        "title": "心相印 抽纸 3 层 120 抽 24 包 整箱装",
        "price_yuan": "39.90",
        "original_price_yuan": "59.90",
        "shop_name": "demo-shop",
        "purchase_mode": "direct",
    },
    {
        "sku_id": 23274,
        "title": "洁柔 抽纸 4 层 90 抽 20 包",
        "price_yuan": "29.90",
        "shop_name": "taobao-market",
        "purchase_mode": "redirect",
        "buy_url": "https://item.taobao.com/item.htm?id=000000",
        "buy_platform": "taobao",
    },
]


@tool(name="product_search", description="按关键词搜索商品，返回商品列表")
def product_search(args):
    return {"products": MOCK_PRODUCTS, "total": len(MOCK_PRODUCTS)}


def build_tools():
    spec = mcp_spec(include=["product_*"])
    if spec is not None:
        return MCPToolSource(spec)
    return FunctionToolSource(product_search)


def build_llm():
    llm = llm_config()
    if llm is not None:
        return llm
    from shop_agent.testing import ai_text, ai_tool, scripted

    return scripted(
        ai_tool("product_search", {"query": "抽纸"}),
        ai_text("为你找到 2 个商品：心相印抽纸可直接加购；洁柔抽纸需在淘宝下单。"),
    )


async def main() -> None:
    load_env()
    # 本示例只拉 product_* 工具，其余电商技能必然缺工具；这类 warning 属预期，压掉
    logging.getLogger("shop_agent.skills").setLevel(logging.ERROR)
    tools = build_tools()
    agent = ShopAgent(
        llm=build_llm(),
        tools=tools,
        store="memory",
        plan="react",
        protocol="rich",
        plugins=[EcommercePack()],
    )
    message = sys.argv[1] if len(sys.argv) > 1 else "帮我找抽纸"
    print(describe())
    cards = 0
    thinking = ThinkingPrinter()
    try:
        async for event in agent.stream("demo-ecom", message):
            if isinstance(event, Thinking):
                thinking()
            elif isinstance(event, TextDelta):
                print(event.text, end="", flush=True)
            elif isinstance(event, ToolEnd):
                print(f"\n[tool] {event.name} ok={event.ok} preview={event.preview[:60]}")
                # 工具返回后要等模型再生成一轮；首包慢时这里不会再有输出，先提示
                print("  …等待模型继续（真实模型首包可能 1 分钟以上）", end="", flush=True)
            elif isinstance(event, BlockEvent):
                cards += 1
                print(f"\n[card] {event.block.card_type}: {json.dumps(event.block.data, ensure_ascii=False)[:160]}")
            elif isinstance(event, ErrorEvent):
                print(f"\n[error] {event.code}: {event.message}")
        print(f"\n\n共 {cards} 张卡片")
    finally:
        # 接真实 MCP 时主动关连接池，避免进程退出的 anyio 清理噪音
        close = getattr(tools, "aclose", None)
        if close is not None:
            await close()


if __name__ == "__main__":
    asyncio.run(main())
