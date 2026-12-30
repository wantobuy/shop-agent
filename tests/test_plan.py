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
from shop_agent.core.runner.plan import (
    PlanBudget,
    PlanRunner,
    PlanStep,
    _build_digest,
    _render_digest_block,
    parse_steps,
)
from shop_agent.core.tools.policy import _signature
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
    # 中间步骤的文字不透传给用户（只内部收集作 step.output）；
    # 只有最后一步（汇总）的文字才流给用户。
    assert "总结完成" in text
    assert "搜索完成" not in text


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


# ---------- 商品索引 / 卡片种子：plan 多步一致性 ----------


def test_extract_product_index_groups_by_query_and_dedupes_by_product_id():
    """中间步骤索引：按 query 分组、每组最多 2 件代表、跨 query 按 product_id 去重。"""
    from shop_agent.core.runner.plan import _extract_product_index

    tool_results = [
        {"ok": True, "name": "product_search", "args": {"query": "冲锋衣"}, "data": {"products": [
            {"product_id": 1, "sku_id": 101, "title": "北面冲锋衣", "price_yuan": "599"},
            {"product_id": 2, "sku_id": 102, "title": "哥伦比亚冲锋衣", "price_yuan": "459"},
            {"product_id": 3, "sku_id": 103, "title": "拓路者冲锋衣", "price_yuan": "699"},
        ]}},
        {"ok": True, "name": "product_search", "args": {"query": "登山鞋"}, "data": {"products": [
            {"product_id": 4, "sku_id": 104, "title": "某某登山鞋", "price_yuan": "399"},
            # 同 product_id 重复出现（不同 query），应被去重
            {"product_id": 1, "sku_id": 101, "title": "北面冲锋衣(重复)", "price_yuan": "599"},
        ]}},
        # SPU 结构：matched_sku_ids[0] 是真实 sku_id
        {"ok": True, "name": "product_lookup", "args": {}, "data": {"products": [
            {"id": 900, "title": "SPU登山包", "matched_sku_ids": [105], "price_yuan": "259"},
        ]}},
        # 非商品工具结果应被忽略
        {"ok": True, "name": "cart_view", "data": {"cart": {"items": []}}},
    ]

    groups = _extract_product_index(tool_results)
    # 3 个 query 分组（冲锋衣/登山鞋/SPU lookup）
    assert len(groups) == 3
    # 冲锋衣：3 件商品，最多展示 2 件代表
    assert groups[0]["query"] == "冲锋衣"
    assert groups[0]["recall_count"] == 3
    assert len(groups[0]["representatives"]) == 2
    assert groups[0]["representatives"][0]["sku_id"] == 101
    # 登山鞋：去重后只有 1 件（product_id=1 被前面冲锋衣组去重掉了）
    assert groups[1]["query"] == "登山鞋"
    assert groups[1]["recall_count"] == 2  # 后端返回 2 条
    assert len(groups[1]["representatives"]) == 1  # 去重后只剩 1 件
    assert groups[1]["representatives"][0]["sku_id"] == 104


def test_render_product_index_block_contains_query_groups_and_constraints():
    """索引块渲染：按 query 分组展示召回数 + 代表商品 + 硬约束文案。"""
    from shop_agent.core.runner.plan import _render_product_index_block

    block = _render_product_index_block([
        {"query": "冲锋衣", "recall_count": 12, "representatives": [
            {"sku_id": 101, "title": "北面冲锋衣", "price": "599", "mode": "direct"},
            {"sku_id": 102, "title": "哥伦比亚冲锋衣", "price": "459", "mode": "redirect"},
        ]},
        {"query": "驱蚊液", "recall_count": 0, "representatives": []},
    ])
    assert "已检索商品索引" in block
    assert "「冲锋衣」召回 12 件" in block
    assert "sku_id=101 北面冲锋衣 ¥599" in block
    assert "sku_id=102 哥伦比亚冲锋衣 ¥459（外链）" in block
    assert "「驱蚊液」召回 0 件" in block
    assert "禁止编造索引外的商品" in block


def test_render_product_index_block_empty_returns_empty():
    from shop_agent.core.runner.plan import _render_product_index_block

    assert _render_product_index_block([]) == ""


def test_render_cards_seed_block_matches_user_cards():
    """汇总步骤卡片种子块：与用户看到的卡片同源同序，含硬约束。"""
    from shop_agent.core.runner.plan import _render_cards_seed_block

    block = _render_cards_seed_block([
        {"sku_id": 101, "title": "北面冲锋衣", "price_yuan": "599", "purchase_mode": "direct"},
        {"sku_id": 102, "title": "某某登山鞋", "price_yuan": "399", "purchase_mode": "redirect"},
    ])
    assert "最终商品卡片" in block
    assert "共 2 件" in block
    assert "sku_id=101 北面冲锋衣 ¥599" in block
    assert "sku_id=102 某某登山鞋 ¥399（外链）" in block
    assert "禁止提及列表外的商品" in block


def test_render_cards_seed_block_empty_returns_empty():
    from shop_agent.core.runner.plan import _render_cards_seed_block

    assert _render_cards_seed_block([]) == ""


async def test_plan_last_step_uses_cards_seed_provider():
    """最后一步（汇总）通过 product_cards_provider 钩子拿到卡片列表，喂给 LLM。

    验证：汇总步骤的 step_prompt 含「最终商品卡片」块，而非「已检索商品索引」块。
    """
    captured: dict[str, list] = {"step_prompts": []}

    class CaptureLLM:
        def bind_tools(self, tools, **kwargs):
            return self

        async def ainvoke(self, messages):
            return AIMessage(content=PLAN_JSON)

        async def astream(self, messages):
            # 抓每步 step_prompt（它被拼进 system message）
            sys_msg = next((m for m in messages if isinstance(m, SystemMessage)), None)
            if sys_msg is not None:
                captured["step_prompts"].append(sys_msg.content)
            yield AIMessageChunk(content="完成")

    # 模拟 pack 注册的钩子：返回 2 件卡片
    def fake_provider(tool_results):
        return [
            {"sku_id": 101, "title": "北面冲锋衣", "price_yuan": "599", "purchase_mode": "direct"},
            {"sku_id": 102, "title": "某某登山鞋", "price_yuan": "399", "purchase_mode": "direct"},
        ]

    agent = ShopAgent(
        llm=CaptureLLM(),
        tools=FunctionToolSource(product_search),
        plan="plan_execute",
    )
    await agent.setup()
    # 直接调 runner._execute 测钩子路径（跳过 stream，手动构造 ctx）
    runner = agent.executor.runners["plan_execute"]
    ctx = ExecutionContext(session_id="p-cards")
    ctx.scratch["product_cards_provider"] = fake_provider
    ctx.scratch["persist"] = False

    state = RunState(
        messages=[HumanMessage(content="帮我列户外清单")],
        user_text="帮我列户外清单",
        extra={"tool_results": [
            {"ok": True, "name": "product_search", "data": {"products": [
                {"sku_id": 101, "title": "北面冲锋衣", "price_yuan": "599"},
                {"sku_id": 102, "title": "某某登山鞋", "price_yuan": "399"},
            ]}},
        ]},
    )

    events = [ev async for ev in runner._execute(
        ctx, state,
        [PlanStep(key="s0", title="查冲锋衣"), PlanStep(key="s1", title="汇总推荐")],
        PlanBudget(max_steps=4, max_replans=0),
    )]

    # 两步的 step_prompt 都被抓了
    assert len(captured["step_prompts"]) == 2
    # 第一步（中间）：应该含「已检索商品索引」
    assert "已检索商品索引" in captured["step_prompts"][0]
    # 第二步（汇总）：应该含「最终商品卡片」而非索引
    assert "最终商品卡片" in captured["step_prompts"][1]
    assert "已检索商品索引" not in captured["step_prompts"][1]
    # 汇总步骤喂入的卡片必须出现在 prompt 里
    assert "北面冲锋衣" in captured["step_prompts"][1]
    assert "sku_id=101" in captured["step_prompts"][1]

    assert isinstance(events[-1], Done)


def test_dedupe_signature_strips_injected_args():
    """dedupe 签名必须剥离 InjectArgs 注入的字段，否则跨步骤重复搜索拦不住。

    场景：步骤 1 模型调 product_search(query=登山鞋)，InjectArgs 注入 agent_user_ref；
    步骤 2 模型又调 product_search(query=登山鞋)，又被注入同样的 agent_user_ref。
    两次调用的意图（query）相同，dedupe 应该拦住步骤 2。
    """
    sig_before_inject = _signature("product_search", {"query": "登山鞋"})
    sig_after_inject = _signature(
        "product_search", {"query": "登山鞋", "agent_user_ref": "13641224075"}
    )
    # 注入字段不参与签名 → 两次签名一致 → dedupe 能识别为重复
    assert sig_before_inject == sig_after_inject
    # 不同 query 签名必须不同
    sig_other = _signature("product_search", {"query": "冲锋衣"})
    assert sig_before_inject != sig_other


def test_build_digest_tracks_recall_and_empty():
    """digest 必须追踪每个 query 的召回数 + 识别 0 条的 query。"""
    results = [
        {
            "name": "product_search",
            "ok": True,
            "args": {"query": "防晒霜"},
            "data": {"products": [{"sku_id": 1}, {"sku_id": 2}]},
        },
        {
            "name": "product_search",
            "ok": True,
            "args": {"query": "墨镜"},
            "data": {"products": [{"sku_id": 3}]},
        },
        {
            "name": "product_search",
            "ok": True,
            "args": {"query": "驱蚊液"},
            "data": {"products": []},  # 召回 0 条
        },
        {
            "name": "product_search",
            "ok": True,
            "args": {"query": "防晒霜", "filters": {"price_max": 200}},
            "data": {"products": [{"sku_id": 1}, {"sku_id": 2}, {"sku_id": 4}]},  # 换 filters
        },
    ]
    digest = _build_digest(results)
    assert digest["queries"] == ["防晒霜", "墨镜", "驱蚊液"]
    # 同 query 换 filters 取最大召回数（不是累加）
    assert digest["recall_counts"]["防晒霜"] == 3  # max(2, 3)
    assert digest["recall_counts"]["墨镜"] == 1
    assert digest["recall_counts"]["驱蚊液"] == 0
    assert digest["empty_queries"] == ["驱蚊液"]
    assert digest["total_products"] == 4  # 3 + 1 + 0


def test_render_digest_block_shows_empty_warning():
    """digest 块必须标注 0 条 query + 提示不重复搜。"""
    digest = {
        "queries": ["防晒霜", "驱蚊液"],
        "recall_counts": {"防晒霜": 12, "驱蚊液": 0},
        "empty_queries": ["驱蚊液"],
        "total_products": 12,
    }
    block = _render_digest_block(digest)
    assert "防晒霜: 12件" in block
    assert "驱蚊液: 0件" in block  # 不再用 ❌ 标记，避免模型被带偏去补搜
    assert "驱蚊液" in block  # 空召回 query 仍展示（但不带警告）
    assert "不要重复搜" in block


def test_render_digest_block_empty_returns_empty():
    """无检索结果时 digest 块返回空串。"""
    assert _render_digest_block({}) == ""
    assert _render_digest_block({"queries": []}) == ""


# ---------- search_queries：PlanStep 结构化字段 ----------


def test_parse_steps_extracts_search_queries():
    """规划器输出的 search_queries 必须解析到 PlanStep.search_queries。"""
    text = json.dumps({"steps": [
        {"title": "搜索防晒用品", "tool": "product_search",
         "search_queries": ["防晒霜 SPF50", "防晒衣", "遮阳帽"]},
        {"title": "汇总推荐清单", "tool": None, "search_queries": []},
    ]})
    steps = parse_steps(text)
    assert len(steps) == 2
    assert steps[0].search_queries == ["防晒霜 SPF50", "防晒衣", "遮阳帽"]
    assert steps[1].search_queries == []


def test_parse_steps_fallback_to_categories_field():
    """老的 categories 字段名也要兼容（向后兼容）。"""
    text = json.dumps({"steps": [
        {"title": "搜防晒", "categories": ["防晒霜"]},
    ]})
    steps = parse_steps(text)
    assert steps[0].search_queries == ["防晒霜"]


def test_parse_steps_no_search_queries_returns_empty():
    """模型没输出 search_queries 时，字段为空列表（保守 fallback 用）。"""
    text = json.dumps({"steps": [{"title": "搜防晒"}]})
    steps = parse_steps(text)
    assert steps[0].search_queries == []
