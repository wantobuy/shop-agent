import asyncio
import json

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage

from shop_agent import (
    Done,
    ExecutionContext,
    FunctionToolSource,
    Message,
    RunState,
    ShopAgent,
    ToolPipeline,
    ToolSet,
    tool,
)
from shop_agent.core.protocol import Approval, Plan, Task, TextDelta
from shop_agent.core.runner.plan import PlanRunner, parse_steps
from shop_agent.testing import ai_text, scripted


@tool(name="product_search", description="搜索商品")
def product_search(args):
    return {"products": []}


@tool(name="checkout", description="结算下单")
def checkout(args):
    return {"order_id": 1}


PLAN_JSON = json.dumps(
    {"steps": [{"title": "搜索商品"}, {"title": "总结推荐"}]}, ensure_ascii=False
)


async def test_plan_runs_all_steps():
    agent = ShopAgent(
        llm=scripted(ai_text(PLAN_JSON), ai_text("搜索完成"), ai_text("总结完成")),
        tools=FunctionToolSource(product_search),
        plan="plan_execute",
    )
    events = [event async for event in agent.stream("p1", "帮我找显示器")]
    types = [type(e).__name__ for e in events]

    assert "Plan" in types
    assert any(isinstance(e, Plan) and e.status == "done" for e in events)
    assert any(isinstance(e, Task) and e.status == "done" for e in events)
    assert isinstance(events[-1], Done) and events[-1].reason == "stop"

    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert "搜索完成" in text and "总结完成" in text


async def test_plan_pauses_before_high_risk_tool():
    plan = json.dumps({"steps": [{"title": "下单", "tool": "checkout"}]}, ensure_ascii=False)
    agent = ShopAgent(
        llm=scripted(ai_text(plan)),
        tools=FunctionToolSource(checkout),
        plan="plan_execute",
    )
    events = [event async for event in agent.stream("p2", "帮我下单")]

    approvals = [e for e in events if isinstance(e, Approval)]
    assert approvals and approvals[0].status == "pending"
    assert approvals[0].payload["tool"] == "checkout"
    assert any(isinstance(e, Plan) and e.status == "paused" for e in events)
    assert isinstance(events[-1], Done) and events[-1].reason == "paused"


async def test_plan_falls_back_to_single_step_when_parse_fails():
    agent = ShopAgent(
        llm=scripted(ai_text("这不是 JSON"), ai_text("直接回答")),
        tools=FunctionToolSource(product_search),
        plan="plan_execute",
    )
    events = [event async for event in agent.stream("p3", "随便问问")]
    assert any(isinstance(e, Plan) for e in events)
    assert isinstance(events[-1], Done)


class RecordingLLM:
    """记录规划与每个步骤实际收到的消息，用来验证历史是否带入。"""

    def __init__(self) -> None:
        self.plan_messages: list = []
        self.step_messages: list[list] = []

    def bind_tools(self, tools, **kwargs):
        return self

    async def ainvoke(self, messages):
        self.plan_messages = list(messages)
        return AIMessage(content=PLAN_JSON)

    async def astream(self, messages):
        self.step_messages.append(list(messages))
        yield AIMessageChunk(content="完成")


def test_plan_prompt_forbids_cart_add_without_explicit_request():
    from shop_agent.core.runner.plan import _PLAN_SYSTEM

    assert "购买清单" in _PLAN_SYSTEM
    assert "禁止规划 cart_add" in _PLAN_SYSTEM


def test_parse_steps_accepts_prose_around_json():
    steps = parse_steps(
        '说明文字\n{"steps":[{"title":"第一步"},{"title":"第二步","tool":"product_search"}]}\n以上'
    )
    assert [s.title for s in steps] == ["第一步", "第二步"]
    assert steps[1].tool == "product_search"


def test_plan_messages_use_skill_brief_but_exclude_runtime_skill_prompt():
    runner = PlanRunner(llm=RecordingLLM(), pipeline=ToolPipeline(ToolSet()))
    state = RunState(
        messages=[
            SystemMessage(content="对比技能：必须输出 Markdown 表格"),
            HumanMessage(content="旧问题"),
            HumanMessage(content="当前问题"),
        ],
        user_text="当前问题",
        extra={
            "skill_brief": (
                "当前技能：compare_skill\n"
                "技能目标：对比多件商品的价格、参数并给购买建议\n"
                "技能可用工具：product_lookup、product_detail"
            )
        },
    )

    messages = runner._plan_messages("规划指令", state)

    assert isinstance(messages[0], SystemMessage)
    assert "规划指令" in messages[0].content
    assert "compare_skill" in messages[0].content
    assert "product_lookup" in messages[0].content
    assert "Markdown 表格" not in messages[0].content
    assert sum(isinstance(m, SystemMessage) for m in messages) == 1
    assert any("旧问题" in str(m.content) for m in messages)


async def test_shop_agent_reuses_router_llm_for_planning():
    class RouterWithLLM:
        def __init__(self, llm):
            self.llm = llm

        async def decide(self, ctx, state, text):
            return None

    router_llm = RecordingLLM()
    agent = ShopAgent(
        llm=scripted(ai_text("ok")),
        tools=FunctionToolSource(product_search),
        router=RouterWithLLM(router_llm),
    )
    await agent.setup()

    runner = agent.executor.runners["plan_execute"]
    assert runner.plan_llm is router_llm
    assert runner.llm is agent.llm


async def test_plan_uses_dedicated_plan_llm():
    plan_llm = RecordingLLM()
    runner = PlanRunner(
        llm=object(),  # 步骤执行模型，_plan 不应使用它
        pipeline=ToolPipeline(ToolSet()),
        plan_llm=plan_llm,
    )

    steps = await runner._plan(
        ExecutionContext(session_id="s"), RunState(messages=[], user_text="测试")
    )

    assert [s.title for s in steps] == ["搜索商品", "总结推荐"]
    assert plan_llm.plan_messages


async def test_plan_timeout_returns_empty_for_fallback():
    class SlowLLM:
        async def ainvoke(self, messages):
            await asyncio.sleep(1)
            return AIMessage(content='{"steps":[{"title":"不会到这里"}]}')

    runner = PlanRunner(
        llm=SlowLLM(),
        pipeline=ToolPipeline(ToolSet()),
        plan_timeout=0.01,
    )
    steps = await runner._plan(
        ExecutionContext(session_id="s"), RunState(messages=[], user_text="测试")
    )

    assert steps == []


async def test_plan_carries_conversation_history_into_planning_and_steps():
    llm = RecordingLLM()
    agent = ShopAgent(
        llm=llm,
        tools=FunctionToolSource(product_search),
        plan="plan_execute",
    )
    await agent.store.append(
        "p-history",
        [
            Message(role="user", content="去阿尔山的清单：冲锋衣、登山杖、速食食品"),
            Message(role="assistant", content="收到，需要我帮你逐个找吗？"),
        ],
    )

    events = [
        event
        async for event in agent.stream("p-history", "上面的清单，给我分别找下")
    ]

    assert isinstance(events[-1], Done)
    assert any("冲锋衣" in str(m.content) for m in llm.plan_messages)
    assert llm.step_messages
    assert any("冲锋衣" in str(m.content) for m in llm.step_messages[0])
