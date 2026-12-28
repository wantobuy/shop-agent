import asyncio

from shop_agent import ExecutionContext, Forbid, InjectArgs, ToolCall, ToolPipeline, ToolSet, UpstreamGate
from shop_agent.core.tools.policy import ToolPolicy
from shop_agent.core.tools.registry import ToolSpec


def _echo_tool(seen: dict):
    async def call(args, ctx=None):
        seen.update(args)
        return {"ok": True}

    return ToolSpec(name="checkout", description="下单", parameters={"type": "object"}, fn=call)


def _ctx(**kwargs) -> ExecutionContext:
    return ExecutionContext(session_id="s", **kwargs)


async def test_inject_args_fills_identity():
    seen: dict = {}
    pipeline = ToolPipeline(
        ToolSet([_echo_tool(seen)]),
        middleware=[InjectArgs({"agent_user_ref": "user_ref", "agent_code": "tenant"})],
    )
    ctx = _ctx(user_ref="13800138000", tenant="demo")
    result = await pipeline.invoke(ctx, ToolCall(name="checkout", args={}))
    assert result.ok
    assert seen["agent_user_ref"] == "13800138000"
    assert seen["agent_code"] == "demo"


def test_policy_reset_counts_keeps_dedupe():
    policy = ToolPolicy(max_calls=1, watch=("product_search",))
    ctx = _ctx()

    assert policy.reject_reason(ctx, "product_search", {"query": "a"}) is None
    policy.note(ctx, "product_search", {"query": "a"})
    assert policy.reject_reason(ctx, "product_search", {"query": "b"}) is not None

    policy.reset_counts(ctx)
    assert policy.reject_reason(ctx, "product_search", {"query": "b"}) is None
    # dedupe 不随步骤重置：相同查询仍应被拦
    assert policy.reject_reason(ctx, "product_search", {"query": "a"}) is not None


async def test_inject_args_skips_undeclared_parameter():
    seen: dict = {}

    async def guide_search(args, ctx=None):
        seen.update(args)
        return {"ok": True}

    spec = ToolSpec(
        name="guide_search",
        description="旅行攻略",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "additionalProperties": False,
        },
        fn=guide_search,
    )
    pipeline = ToolPipeline(
        ToolSet([spec]),
        middleware=[InjectArgs({"agent_user_ref": "user_ref"})],
    )
    result = await pipeline.invoke(
        _ctx(user_ref="u1"), ToolCall(name="guide_search", args={"query": "阿尔山"})
    )

    assert result.ok
    assert seen == {"query": "阿尔山"}


async def test_tool_error_payload_is_not_ok():
    async def guide_search(args, ctx=None):
        return {"error": "validation_error", "message": "缺少必填参数"}

    spec = ToolSpec(
        name="guide_search",
        description="旅行攻略",
        parameters={"type": "object"},
        fn=guide_search,
    )
    pipeline = ToolPipeline(ToolSet([spec]))
    result = await pipeline.invoke(_ctx(), ToolCall(name="guide_search", args={}))

    assert result.ok is False
    assert "缺少必填参数" in (result.error or "")


async def test_inject_args_does_not_override_existing():
    seen: dict = {}
    pipeline = ToolPipeline(
        ToolSet([_echo_tool(seen)]),
        middleware=[InjectArgs({"agent_user_ref": "user_ref"})],
    )
    await pipeline.invoke(_ctx(user_ref="a"), ToolCall(name="checkout", args={"agent_user_ref": "explicit"}))
    assert seen["agent_user_ref"] == "explicit"


async def test_inject_args_overwrite_forces_identity():
    """身份字段（agent_user_ref）必须 overwrite=True：模型编造的 ref 会被强制覆盖成服务端值。

    回归：之前 overwrite=False 导致模型自编 agent_user_ref → MCP 侧 resolve_user
    当成新匿名用户 → 购物车/订单查不到数据。
    """
    seen: dict = {}
    pipeline = ToolPipeline(
        ToolSet([_echo_tool(seen)]),
        middleware=[InjectArgs({"agent_user_ref": "user_ref"}, overwrite=True)],
    )
    await pipeline.invoke(
        _ctx(user_ref="phone_13800138000"),
        ToolCall(name="checkout", args={"agent_user_ref": "model_fabricated"}),
    )
    # 服务端值强制覆盖模型编造的值
    assert seen["agent_user_ref"] == "phone_13800138000"


async def test_forbid_blocks_model_direct_call():
    seen: dict = {}
    pipeline = ToolPipeline(
        ToolSet([_echo_tool(seen)]),
        middleware=[Forbid(patterns=("pay", "checkout*"))],
    )
    result = await pipeline.invoke(_ctx(), ToolCall(name="checkout", args={}))
    assert result.ok is False
    assert "确认流程" in (result.error or "")
    assert seen == {}


async def test_policy_dedupes_identical_search():
    """相同入参的重复搜索直接拦回，不同条件仍放行。"""
    from shop_agent.core.tools.policy import ToolPolicy

    seen: list[dict] = []

    async def call(args, ctx=None):
        seen.append(args)
        return {"products": []}

    spec = ToolSpec(name="product_search", fn=call)
    pipeline = ToolPipeline(
        ToolSet([spec]), policy=ToolPolicy(max_calls=5, watch=("product_search",))
    )
    ctx = _ctx(user_ref="u1")

    first = await pipeline.invoke(ctx, ToolCall(name="product_search", args={"query": "显示器"}))
    dup = await pipeline.invoke(ctx, ToolCall(name="product_search", args={"query": "显示器"}))
    other = await pipeline.invoke(ctx, ToolCall(name="product_search", args={"query": "键盘"}))

    assert first.ok is True
    assert dup.ok is False and "已执行过" in (dup.error or "")
    assert other.ok is True
    assert seen == [{"query": "显示器"}, {"query": "键盘"}]  # 重复那次没真的执行


async def test_idempotent_key_reuse_skips_execution():
    """幂等键命中已成功记录时直接复用，不再执行（崩溃重发/双击都不会重复下单）。"""
    executed: list[dict] = []

    async def call(args, ctx=None):
        executed.append(args)
        return {"order_id": "o1"}

    class Ledger:
        async def record_tool_call(self, *args, **kwargs) -> None:
            return None

        async def find_tool_call(self, session_id: str, key: str):
            if key == "k-1":
                return {"ok": True, "status": "succeeded", "name": "checkout"}
            return None

    pipeline = ToolPipeline(
        ToolSet([ToolSpec(name="checkout", description="下单", fn=call)]), ledger=Ledger()
    )
    ctx = _ctx()
    reused = await pipeline.invoke(ctx, ToolCall(name="checkout", args={"idempotency_key": "k-1"}))
    assert reused.ok is True
    assert reused.data["reused"] is True
    assert executed == []  # 已提交过，这次没有真的执行

    fresh = await pipeline.invoke(ctx, ToolCall(name="checkout", args={"idempotency_key": "k-2"}))
    assert fresh.data == {"order_id": "o1"}
    assert len(executed) == 1


async def test_gate_limits_concurrency():
    gate = UpstreamGate(llm=1, tool=1, search=1)
    running = 0
    peak = 0

    async def call(args, ctx=None):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1
        return {"ok": True}

    spec = ToolSpec(name="slow_tool", fn=call)
    pipeline = ToolPipeline(ToolSet([spec]), gate=gate)
    await asyncio.gather(*[pipeline.invoke(_ctx(), ToolCall(name="slow_tool", args={})) for _ in range(5)])
    assert peak == 1
    assert gate.stats()["tool"] == 0
