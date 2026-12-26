"""04 · 技能：一个 SKILL.md 决定「用哪个工具、怎么答」。

    PYTHONPATH=./src python examples/04_skills.py "抽纸怎么选购"
    PYTHONPATH=./src python examples/04_skills.py "帮我找抽纸"   # 对照组：未命中选购技能，走商品搜索

技能是纯 Markdown（examples/skills/guide/SKILL.md），不用写代码。
命中后本轮工具会被收窄，事件流里的 session.started 会带出 skill 名。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from _env import ThinkingPrinter, describe, llm_config, load_env

from shop_agent import (
    ErrorEvent,
    FunctionToolSource,
    SessionStarted,
    ShopAgent,
    SkillRegistry,
    TextDelta,
    Thinking,
    ToolEnd,
    tool,
)

SKILLS_DIR = Path(__file__).parent / "skills"
TOOL_NAMES = {"product_search", "guide_search"}


@tool(name="product_search", description="按关键词搜索商品")
def product_search(args):
    return {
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


@tool(name="guide_search", description="搜索商品选购指南与避坑攻略")
def guide_search(args):
    return {
        "guides": [
            {
                "title": "抽纸选购指南",
                "summary": "优先选原生木浆、3 层及以上；认准执行标准 GB/T 20808，整箱囤货看单包到手价",
            }
        ]
    }


def show_selection(registry: SkillRegistry, text: str) -> str:
    """只做技能匹配预览：证明「哪句话会命中哪个技能」。"""
    skill = registry.select(text)
    print(f"技能目录：{SKILLS_DIR}")
    print(f"已加载：{registry.names}")
    print(f"「{text}」命中：{skill.name if skill else '无（回退全量工具）'}")
    return skill.name if skill else ""


def script_for(matched: bool):
    """脚本模型按是否命中技能走两条线，方便对照。"""
    from shop_agent.testing import ai_text, ai_tool, scripted

    if matched:
        return scripted(
            ai_tool("guide_search", {"query": "抽纸 选购 攻略"}),
            ai_text("选购抽纸建议优先选原生木浆、3 层及以上，认准执行标准 GB/T 20808；囤货按单包到手价对比更划算。"),
        )
    return scripted(
        ai_tool("product_search", {"query": "抽纸"}),
        ai_text("找到 1 个商品：心相印抽纸 24 包，39.9 元。"),
    )


async def main() -> None:
    load_env()
    text = sys.argv[1] if len(sys.argv) > 1 else "抽纸怎么选购"
    registry = SkillRegistry.load([SKILLS_DIR], available_tools=TOOL_NAMES)
    matched = show_selection(registry, text)

    llm = llm_config() or script_for(bool(matched))

    agent = ShopAgent(
        llm=llm,
        tools=FunctionToolSource(product_search, guide_search),
        store="memory",
        plan="react",
        skills_dirs=[str(SKILLS_DIR)],
        strict_skills=False,  # 没命中技能时回退全量工具
    )
    print(describe())
    thinking = ThinkingPrinter()
    async for event in agent.stream("demo-skill", text):
        if isinstance(event, Thinking):
            thinking()
        elif isinstance(event, SessionStarted):
            print(f"[session] skill={event.skill or '-'} paradigm={event.paradigm}")
        elif isinstance(event, ToolEnd):
            print(f"[tool] {event.name} ok={event.ok} {event.preview[:80]}")
        elif isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
        elif isinstance(event, ErrorEvent):
            print(f"\n[error] {event.code}: {event.message}")
    print()


if __name__ == "__main__":
    asyncio.run(main())
