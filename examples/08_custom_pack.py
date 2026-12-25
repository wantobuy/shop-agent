"""08 · 自定义 Pack：prompt + 必需工具 + 卡片渲染，业务能力不改框架。

    PYTHONPATH=./src python examples/08_custom_pack.py

Pack 适合「一类行业能力」：天气、票务、预约……
换业务就换一个 Pack，ShopAgent 本身不动。
"""
from __future__ import annotations

import asyncio
import json

from _env import ThinkingPrinter, describe, llm_config, load_env

from shop_agent import (
    Block,
    BlockEvent,
    ErrorEvent,
    FunctionToolSource,
    Pack,
    ShopAgent,
    TextDelta,
    Thinking,
    ToolEnd,
    tool,
)


@tool(name="weather", description="查询城市天气")
def weather(args):
    city = str(args.get("city") or "上海")
    return {"city": city, "temp_c": 18, "text": "多云转晴"}


class WeatherPack(Pack):
    """最小的领域包：一段 prompt + 一个卡片。"""

    name = "weather"
    prompt = "回答天气时只使用 weather 工具，不要编造温度。"
    # 装配期契约：当前工具集里没有 weather 就不启动（tool_contract="strict"）
    required_tools = ("weather",)

    async def after_run(self, ctx, state) -> list[Block]:
        blocks: list[Block] = []
        for result in state.extra.get("tool_results") or []:
            if not result.get("ok") or result.get("name") != "weather":
                continue
            data = result.get("data") or {}
            blocks.append(
                Block(
                    kind="card",
                    card_type="weather",
                    data={
                        "city": data.get("city"),
                        "temp_c": data.get("temp_c"),
                        "text": data.get("text"),
                    },
                )
            )
        return blocks


async def main() -> None:
    load_env()

    llm = llm_config()
    if llm is None:
        from shop_agent.testing import ai_text, ai_tool, scripted

        llm = scripted(
            ai_tool("weather", {"city": "上海"}),
            ai_text("上海现在 18℃，多云转晴。"),
        )

    agent = ShopAgent(
        llm=llm,
        tools=FunctionToolSource(weather),
        store="memory",
        plan="react",
        protocol="rich",  # 卡片只在 rich 协议下发
        plugins=[WeatherPack()],
        tool_contract="strict",  # 缺 weather 工具就直接装配失败
    )
    print(describe())
    thinking = ThinkingPrinter()
    async for event in agent.stream("demo-pack", "上海天气怎么样"):
        if isinstance(event, Thinking):
            thinking()
        elif isinstance(event, ToolEnd):
            print(f"[tool] {event.name} ok={event.ok} {event.preview[:80]}")
        elif isinstance(event, BlockEvent):
            print(f"[card] {event.block.card_type} {json.dumps(event.block.data, ensure_ascii=False)}")
        elif isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
        elif isinstance(event, ErrorEvent):
            print(f"[error] {event.code}: {event.message}")
    print()


if __name__ == "__main__":
    asyncio.run(main())
