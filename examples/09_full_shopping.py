"""09 · 完整购物链路：把框架的各个机制串起来。

    PYTHONPATH=./src python examples/09_full_shopping.py          # 本地假工具 + 脚本模型，零配置
    PYTHONPATH=./src python examples/09_full_shopping.py --mcp    # 改用官方 MCP（需 SHOP_MCP_KEY）

用到的机制（一条链路里全部出现）：
    路由 RuleRouter / 技能（Pack 内置 search+cart+payment）/ 中间件 Audit+RateLimit+自定义耗时
    上游闸门 UpstreamGate / Pack 的 Forbid（支付必须用户确认）/ 商品卡 + 购物车卡
    会话存储 + ports_for_store（trace/账本/审批）/ StateEvent 会话快照 / 错误与 done 事件

三轮：
    1) 找抽纸     -> product_search -> 商品卡
    2) 加入购物车 -> cart_add       -> 购物车卡 + state 快照
    3) 付款       -> pay 被 Forbid 拦成 guardrail，提示用户确认

第 3 轮显式给出 batch_id：支付按批次进行，真实场景里它由结算（checkout）产生；
不提供的话模型会反复尝试调用未授权的结算工具。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time

from _env import ThinkingPrinter, describe, llm_config, load_env, mcp_spec, store_spec

from shop_agent import (
    Audit,
    BlockEvent,
    ErrorEvent,
    FunctionToolSource,
    MCPToolSource,
    Middleware,
    RateLimit,
    RouteDecision,
    Rule,
    RuleRouter,
    SessionStarted,
    ShopAgent,
    StateEvent,
    TextDelta,
    Thinking,
    ToolEnd,
    ToolResult,
    ToolStart,
    UpstreamGate,
    make_store,
    ports_for_store,
    tool,
)
from shop_agent.packs.ecommerce import EcommercePack

SESSION = "demo-full-shopping"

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


@tool(name="product_search", description="按关键词搜索商品")
def product_search(args):
    return {"products": MOCK_PRODUCTS, "total": len(MOCK_PRODUCTS)}


@tool(name="cart_add", description="把商品加入购物车")
def cart_add(args):
    sku_id = int(args.get("sku_id") or MOCK_PRODUCTS[0]["sku_id"])
    quantity = int(args.get("quantity") or 1)
    items = [{"sku_id": sku_id, "title": "心相印 抽纸 24 包", "quantity": quantity, "price_yuan": "39.90"}]
    return {"cart": {"items": items, "total_yuan": f"{39.90 * quantity:.2f}"}}


@tool(name="cart_view", description="查看购物车")
def cart_view(args):
    return {"cart": {"items": [], "total_yuan": "0.00"}}


@tool(name="pay", description="发起支付（模型不应直接调用）")
def pay(args):
    return {"ok": True, "pay_url": "https://example.com/pay/1"}


class Timing(Middleware):
    """自定义中间件：每次工具调用打印耗时，便于观察上游快慢。"""

    async def before_tool(self, ctx, call):
        ctx.scratch.setdefault("_t0", {})[call.id or call.name] = time.monotonic()
        return None

    async def after_tool(self, ctx, call, result: ToolResult):
        start = ctx.scratch.get("_t0", {}).pop(call.id or call.name, None)
        cost = (time.monotonic() - start) * 1000 if start else result.latency_ms
        print(f"  [mw] {call.name} ok={result.ok} {cost:.0f}ms")


def build_tools(use_mcp: bool):
    if use_mcp:
        spec = mcp_spec()
        if spec is None:
            print("未配置 SHOP_MCP_URL/KEY，回退本地假工具")
        else:
            # 支付/退款由 Pack 的 Forbid 拦在调用前，不会真的打到 MCP
            return MCPToolSource(spec)
    return FunctionToolSource(product_search, cart_add, cart_view, pay)


def build_llm():
    llm = llm_config()
    if llm is not None:
        return llm
    from shop_agent.testing import ai_text, ai_tool, scripted

    return scripted(
        ai_tool("product_search", {"query": "抽纸"}, call_id="c1"),
        ai_text("找到 2 款抽纸：心相印 24 包 39.9 元，洁柔 20 包 29.9 元。"),
        ai_tool("cart_add", {"sku_id": 54457, "quantity": 1}, call_id="c2"),
        ai_text("已把心相印抽纸加到购物车，合计 39.9 元。"),
        ai_tool("pay", {"batch_id": 1001}, call_id="c3"),
        ai_text("支付需要你在支付卡上点确认，我不能直接发起。"),
    )


def build_router() -> RuleRouter:
    return RuleRouter(
        rules=[
            Rule("guide", patterns=("攻略", "景点"), intent="guide", paradigm="react"),
            Rule("cart", patterns=("购物车", "加购", "加入"), intent="cart", paradigm="react"),
            Rule("checkout", patterns=("付款", "支付", "结算"), intent="checkout", paradigm="react", risk_level="R1"),
        ],
        default=RouteDecision(intent="search", paradigm="react"),
    )


def capability_report(store, ports) -> None:
    print("配置：")
    print(f"  store      {type(store).__name__}（{store_spec('memory')}）")
    print(
        "  ports      "
        f"trace:{type(ports.trace).__name__} ledger:{type(ports.ledger).__name__} "
        f"run:{type(ports.run_store).__name__} approval:{type(ports.approval).__name__}"
    )
    print("  router     RuleRouter(guide / cart / checkout) + 默认 search")
    print("  middleware Audit + RateLimit(product_search≤2) + Timing；Pack 的 Forbid 拦 pay/refund")
    print("  gate       UpstreamGate(llm=4, tool=8, search=2)")
    print("  pack       EcommercePack（技能 + 商品卡 + 购物车卡 + 支付护栏）")


async def run_turn(agent: ShopAgent, router: RuleRouter, message: str) -> None:
    decision = await router.decide(None, None, message)
    print(f"\n>>> {message}")
    print(f"    route: intent={decision.intent} paradigm={decision.paradigm} risk={decision.risk_level}")

    thinking = ThinkingPrinter()
    async for event in agent.stream(SESSION, message, user_ref="user-001"):
        if isinstance(event, SessionStarted):
            print(f"    session: skill={event.skill or '-'} paradigm={event.paradigm}")
        elif isinstance(event, Thinking):
            thinking()
        elif isinstance(event, ToolStart):
            print(f"    [tool] {event.name} args={event.args}")
        elif isinstance(event, ToolEnd):
            flag = "ok" if event.ok else f"blocked({event.error})"
            print(f"    [tool] {event.name} {flag}")
        elif isinstance(event, BlockEvent):
            payload = json.dumps(event.block.data, ensure_ascii=False)[:120]
            print(f"    [card] {event.block.card_type}: {payload}")
        elif isinstance(event, StateEvent):
            snapshot = event.snapshot or {}
            keys = {k: snapshot[k] for k in ("cart_items", "session_type") if k in snapshot}
            print(f"    [state] {json.dumps(keys, ensure_ascii=False)[:160]}")
        elif isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
        elif isinstance(event, ErrorEvent):
            print(f"    [error] {event.code}: {event.message}")
    print()


async def main() -> None:
    load_env()
    # 本地假工具只有部分电商工具，内置技能的其它工具必然报缺；这类 warning 属预期
    logging.getLogger("shop_agent.skills").setLevel(logging.ERROR)
    logging.getLogger("shop_agent.tools").setLevel(logging.WARNING)

    use_mcp = "--mcp" in sys.argv
    store = make_store(store_spec("memory"))
    ports = ports_for_store(store)
    tools = build_tools(use_mcp)
    router = build_router()

    print(describe())
    capability_report(store, ports)

    agent = ShopAgent(
        llm=build_llm(),
        tools=tools,
        store=store,
        ports=ports,
        plan="auto",                      # 由 router 决定范式
        router=router,
        protocol="rich",                  # 卡片/state 只在 rich 协议下发
        plugins=[
            EcommercePack(),              # 技能 + 卡片 + 支付护栏
            Audit(),                      # 工具调用写 trace
            RateLimit(2, watch=("product_search",), message="本轮搜索已达上限"),
            Timing(),                     # 自定义耗时统计
        ],
        gate=UpstreamGate(llm=4, tool=8, search=2),
        tool_contract="strict",           # product_* 缺失就直接装配失败
    )

    try:
        await run_turn(agent, router, "帮我找抽纸")
        await run_turn(agent, router, "把第一个加入购物车")
        await run_turn(agent, router, "支付批次 batch_id=1001，直接付款")

        history = await store.load(SESSION)
        print(f"\n会话 {SESSION} 共 {len(history)} 条消息；换 SHOP_HARNESS_STORE 到 PG 后可跨进程恢复")
        print("支付/退款被拦是 Pack 的 Forbid 在工作：真实支付必须由宿主拿审批令牌发起")
    finally:
        close = getattr(tools, "aclose", None)
        if close is not None:
            await close()
        store_close = getattr(store, "close", None)
        if store_close is not None:
            await store_close()


if __name__ == "__main__":
    asyncio.run(main())
