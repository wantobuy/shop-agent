"""L1 轻量示例：能跑的最小电商 agent（无 Key 时用脚本模型演示工具调用与事件流）。

    PYTHONPATH=./src python examples/01_lite_chat.py "帮我找抽纸"
    # 接真实模型：cp examples/.env.example examples/.env 后填 SHOP_LLM_API_KEY
"""
from __future__ import annotations

import asyncio
import sys

from _env import ThinkingPrinter, describe, llm_config, load_env

from shop_agent import ErrorEvent, FunctionToolSource, ShopAgent, TextDelta, Thinking, ToolEnd, tool


@tool(name="product_search", description="按关键词搜索商品")
def product_search(args):
    query = args.get("query", "抽纸") if isinstance(args, dict) else "抽纸"
    return {
        "query": query,
        "products": [
            {
                "sku_id": 54457,
                "title": "心相印 抽纸 3 层 120 抽 24 包",
                "price_yuan": "39.90",
                "shop_name": "demo-shop",
            }
        ],
        "total": 1,
    }


def build_llm():
    llm = llm_config()
    if llm is not None:
        return llm
    from shop_agent.testing import ai_text, ai_tool, scripted

    return scripted(
        ai_tool("product_search", {"query": "抽纸"}),
        ai_text("为您找到 1 款商品：心相印抽纸 3 层 120 抽 24 包，39.9 元（demo-shop）。"),
    )


async def main() -> None:
    load_env()
    agent = ShopAgent(
        llm=build_llm(),
        tools=FunctionToolSource(product_search),
        store="memory",
        plan="auto",
        protocol="text",
    )
    message = sys.argv[1] if len(sys.argv) > 1 else "帮我找抽纸"
    print(describe())
    thinking = ThinkingPrinter()
    async for event in agent.stream("demo", message):
        if isinstance(event, Thinking):
            thinking()
        elif isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
        elif isinstance(event, ToolEnd):
            print(f"\n[tool] {event.name} ok={event.ok}")
        elif isinstance(event, ErrorEvent):
            # 模型/网络失败只发 error 事件，不打印就会看起来「什么都没输出」
            print(f"\n[error] {event.code}: {event.message}")
    print()


if __name__ == "__main__":
    asyncio.run(main())
