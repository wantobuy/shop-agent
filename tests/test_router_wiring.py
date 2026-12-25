"""域名路由接入：router 决定 auto 范式，显式 plan 永远优先。"""
from __future__ import annotations

from shop_agent import (
    Done,
    FunctionToolSource,
    Plan,
    Route,
    RouteDecision,
    SessionStarted,
    ShopAgent,
    tool,
)
from shop_agent.testing import ai_text, scripted


@tool(name="echo", description="回显参数")
def echo(args):
    return {"echo": args}


class FakeRouter:
    def __init__(self, decision: RouteDecision | None = None, error: Exception | None = None):
        self.decision = decision or RouteDecision(
            intent="search", paradigm="none", risk_level="R0", confidence=0.9, reason="fake"
        )
        self.error = error
        self.calls: list[str] = []

    async def decide(self, ctx, state, text):
        self.calls.append(text)
        if self.error is not None:
            raise self.error
        return self.decision


def _agent(router):
    return ShopAgent(
        llm=scripted(ai_text("好的")),
        tools=FunctionToolSource(echo),
        plan="auto",
        router=router,
    )


async def test_router_emits_route_and_selects_paradigm():
    router = FakeRouter(RouteDecision(intent="chat", paradigm="none", reason="rule:chat"))
    events = [event async for event in _agent(router).stream("s1", "你好")]

    assert isinstance(events[0], SessionStarted)
    assert events[0].paradigm == "none"
    route = next(e for e in events if isinstance(e, Route))
    assert route.paradigm == "none"
    assert route.reason == "rule:chat"
    assert router.calls == ["你好"]
    assert isinstance(events[-1], Done)


async def test_router_can_select_plan_execute():
    router = FakeRouter(RouteDecision(intent="compare", paradigm="plan_execute", reason="rule:compare"))
    agent = ShopAgent(
        llm=scripted(
            ai_text('{"steps":[{"title":"搜索商品"}]}'),  # PlanRunner 规划
            ai_text("结果"),                              # 单步 LoopRunner
        ),
        tools=FunctionToolSource(echo),
        plan="auto",
        router=router,
    )

    events = [event async for event in agent.stream("s-plan", "对比一下")]

    route = next(e for e in events if isinstance(e, Route))
    assert route.paradigm == "plan_execute"
    assert any(isinstance(e, Plan) and e.status == "done" for e in events)
    assert isinstance(events[-1], Done)


async def test_explicit_plan_skips_router():
    router = FakeRouter(RouteDecision(intent="search", paradigm="plan_execute"))
    agent = _agent(router)

    events = [event async for event in agent.stream("s2", "随便看看", plan="none")]

    assert events[0].paradigm == "none"
    assert not any(isinstance(e, Route) for e in events)
    assert router.calls == []
    assert isinstance(events[-1], Done)


async def test_router_error_falls_back_to_auto():
    router = FakeRouter(error=RuntimeError("classifier down"))
    events = [event async for event in _agent(router).stream("s3", "你好")]

    # auto + 有工具 -> react；路由异常不能中断对话
    assert events[0].paradigm == "react"
    assert not any(isinstance(e, Route) for e in events)
    assert isinstance(events[-1], Done)


async def test_unknown_paradigm_falls_back_to_react():
    router = FakeRouter(RouteDecision(intent="x", paradigm="bogus", reason="bad"))
    events = [event async for event in _agent(router).stream("s4", "你好")]

    route = next(e for e in events if isinstance(e, Route))
    assert route.paradigm == "react"
    assert isinstance(events[-1], Done)
