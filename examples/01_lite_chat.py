"""L1 轻量示例：能跑的最小 agent（无 Key 时用脚本模型演示事件流）。

    PYTHONPATH=./src python examples/01_lite_chat.py "现在几点"
    # 接真实模型：cp examples/.env.example examples/.env 后填 SHOP_LLM_API_KEY
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime

from _env import ThinkingPrinter, describe, llm_config, load_env

from shop_agent import ErrorEvent, FunctionToolSource, ShopAgent, TextDelta, Thinking, ToolEnd, tool


@tool(description="返回当前时间（ISO 字符串）")
def current_time(args):
    return {"now": datetime.now().isoformat(timespec="seconds")}


def build_llm():
    llm = llm_config()
    if llm is not None:
        return llm
    from shop_agent.testing import ai_text, scripted

    return scripted(ai_text("（脚本模型）你好，这是 shop_agent 的最小示例。配置 SHOP_LLM_API_KEY 即可接真实模型。"))


async def main() -> None:
    load_env()
    agent = ShopAgent(
        llm=build_llm(),
        tools=FunctionToolSource(current_time),
        store="memory",
        plan="auto",
        protocol="text",
    )
    message = sys.argv[1] if len(sys.argv) > 1 else "你好"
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
