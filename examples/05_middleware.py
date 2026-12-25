"""05 · 中间件：审计、限流、拦截高危工具，都不改业务代码。

    PYTHONPATH=./src python examples/05_middleware.py

脚本模型故意连调两次 product_search、再直接调 pay：
- RateLimit 把第二次搜索拦成 guardrail；
- Forbid 把模型直接发起的支付拦下来（支付必须走用户确认）。
"""
from __future__ import annotations

import asyncio
import time

from _env import ThinkingPrinter, describe, llm_config, load_env

from shop_agent import (
    ErrorEvent,
    Forbid,
    FunctionToolSource,
    Middleware,
    RateLimit,
    ShopAgent,
    TextDelta,
    Thinking,
    ToolEnd,
    ToolResult,
    tool,
)


@tool(name="product_search", description="按关键词搜索商品")
def product_search(args):
    return {
        "products": [{"sku_id": 54457, "title": "心相印 抽纸 3 层 120 抽 24 包", "price_yuan": "39.90"}],
        "total": 1,
    }


@tool(name="pay", description="发起支付")
def pay(args):
    return {"ok": True, "pay_url": "https://example.com/pay/123"}


class LogCalls(Middleware):
    """自定义中间件：打印每次调用的入参、耗时，便于排查模型乱调工具。"""

    async def before_tool(self, ctx, call):
        ctx.scratch.setdefault("_mw_t0", {})[call.id or call.name] = time.monotonic()
        print(f"[mw] -> {call.name} {call.args}")
        return None

    async def after_tool(self, ctx, call, result):
        start = ctx.scratch.get("_mw_t0", {}).pop(call.id or call.name, None)
        cost = (time.monotonic() - start) * 1000 if start else result.latency_ms
        flag = "ok" if result.ok else f"blocked({result.code})"
        print(f"[mw] <- {call.name} {flag} {cost:.0f}ms {result.error or ''}")


class RefundNeedsHuman(Middleware):
    """退款不能由模型自说自话执行：直接返回失败结果，让模型改口。"""

    async def before_tool(self, ctx, call):
        if call.name.startswith("refund"):
            return ToolResult(ok=False, error="退款需人工确认，请引导用户联系客服", code="guardrail")
        return None


def build_llm():
    llm = llm_config()
    if llm is not None:
        return llm
    from shop_agent.testing import ai_text, ai_tool, scripted

    return scripted(
        ai_tool("product_search", {"query": "抽纸"}, call_id="c1"),
        ai_tool("product_search", {"query": "抽纸 24 包"}, call_id="c2"),
        ai_tool("pay", {"order_id": 1}, call_id="c3"),
        ai_text("找到 1 个商品；支付需要你确认后我再发起。"),
    )


async def main() -> None:
    load_env()
    agent = ShopAgent(
        llm=build_llm(),
        tools=FunctionToolSource(product_search, pay),
        store="memory",
        plan="react",
        plugins=[
            LogCalls(),
            RateLimit(1, watch=("product_search",), message="本轮搜索已达上限，请用已有结果作答"),
            Forbid(("pay",), message="支付必须先由用户确认"),
            RefundNeedsHuman(),
        ],
    )
    print(describe())
    thinking = ThinkingPrinter()
    async for event in agent.stream("demo-mw", "帮我找抽纸并付款"):
        if isinstance(event, Thinking):
            thinking()
        elif isinstance(event, ToolEnd):
            print(f"[event] tool.end {event.name} ok={event.ok} {event.error or ''}")
        elif isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
        elif isinstance(event, ErrorEvent):
            print(f"[error] {event.code}: {event.message}")
    print()


if __name__ == "__main__":
    asyncio.run(main())
