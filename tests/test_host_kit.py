"""宿主 kit / 配置工厂 / 工具契约 / state 协议的契约测试。"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from shop_agent import (
    FileStore,
    MemoryStore,
    ShopAgent,
    StatefulStore,
    ToolContractError,
)
from shop_agent.adapters.python import FunctionToolSource, tool
from shop_agent.core.turnbus import LocalTurnBus
from shop_agent.hosts.fastapi import install_agent_api
from shop_agent.packs.ecommerce.pack import EcommercePack
from shop_agent.testing import ai_text, scripted


@tool(name="product_search", description="搜商品")
def product_search(args):
    return {"products": []}


@tool(name="cart_view", description="看购物车")
def cart_view(args):
    return {"carts": []}


def _agent(tools=None, **kwargs) -> ShopAgent:
    return ShopAgent(
        llm=scripted(ai_text("你好，我是导购")),
        tools=FunctionToolSource(*(tools or [product_search, cart_view])),
        store=MemoryStore(),
        **kwargs,
    )


# ---------- P0-2：state 协议 ----------
async def test_stateful_store_contract(tmp_path):
    for store in (MemoryStore(), FileStore(tmp_path)):
        assert isinstance(store, StatefulStore)
        await store.save_state("s1", {"session_type": "support", "pending_orders": [{"id": 1}]},
                               tenant="t1", owner="t1:u1")
        state = await store.load_state("s1")
        assert state["session_type"] == "support"
        metas = await store.list_sessions(tenant="t1", owner="t1:u1")
        assert metas and metas[0].session_type == "support", metas


# ---------- P0-3：配置工厂 ----------
async def test_from_config_builds_pack_and_gate():
    agent = ShopAgent.from_config(
        {
            "llm": scripted(ai_text("hi")),
            "tools": FunctionToolSource(product_search, cart_view),
            "store": "memory",
            "pack": "ecommerce",
            "pack_config": {"payment_secret": "test-secret"},
            "concurrency": {"llm": 2, "tool": 3, "search": 1},
            "tool_contract": "strict",
            "protocol": "rich",
        }
    )
    await agent.setup()
    assert agent.pack("ecommerce") is not None
    assert agent.gate is not None and agent.protocol == "rich"
    assert "product_search" in agent.pipeline.toolset.names


# ---------- P0-4：工具契约 ----------
async def test_tool_contract_strict_rejects_missing_tool():
    agent = _agent(tools=[cart_view], plugins=[EcommercePack()], tool_contract="strict")
    with pytest.raises(ToolContractError):
        await agent.setup()


async def test_tool_contract_warn_allows_missing_tool():
    agent = _agent(tools=[cart_view], plugins=[EcommercePack()], tool_contract="warn")
    await agent.setup()
    assert "cart_view" in agent.pipeline.toolset.names


# ---------- P0-1：宿主 kit ----------
def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _build_app(agent: ShopAgent, bus) -> FastAPI:
    app = FastAPI()

    async def factory():
        return agent

    install_agent_api(app, factory, turn_bus=bus)
    return app


async def test_host_kit_stream_sessions_and_lease():
    bus = LocalTurnBus()
    agent = _agent()
    app = _build_app(agent, bus)

    async with _client(app) as client:
        resp = await client.post(
            "/v1/chat/stream",
            json={"session_id": "sess-1", "message": "你好", "user_ref": "u1", "tenant": "t1"},
        )
        assert resp.status_code == 200, resp.text
        assert "data:" in resp.text and "[DONE]" in resp.text
        assert "session.started" in resp.text

        # 回合结束后租约必须释放，可以再次抢到
        assert await bus.acquire("sess-1", ttl=30) is not None

        # 会话列表 / 详情
        listed = await client.get("/v1/sessions")
        assert listed.status_code == 200
        assert [s["session_id"] for s in listed.json()] == ["sess-1"], listed.text

        detail = await client.get("/v1/sessions/sess-1")
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["session_id"] == "sess-1"
        assert [m["role"] for m in body["messages"]] == ["user", "assistant"], body

        # 重命名 / 删除
        assert (await client.patch("/v1/sessions/sess-1", json={"title": "新标题"})).status_code == 200
        assert (await client.delete("/v1/sessions/sess-1")).status_code == 200
        assert (await client.get("/v1/sessions")).json() == []


async def test_host_kit_conflict_and_attach_and_cancel():
    bus = LocalTurnBus()
    agent = _agent()
    app = _build_app(agent, bus)

    async with _client(app) as client:
        # 手动占住租约，模拟另一个实例正在跑
        token = await bus.acquire("busy", ttl=60)
        assert token is not None
        busy = await client.post("/v1/chat/stream", json={"session_id": "busy", "message": "hi"})
        assert busy.status_code == 409, busy.text
        assert busy.json()["detail"]["code"] == "session_busy"
        await bus.release("busy", token)

        # 无活跃回合时 attach：回放总线里的事件后收尾
        await bus.publish("idle", {"type": "text.delta", "text": "旧内容"})
        attached = await client.get("/v1/sessions/idle/attach")
        assert attached.status_code == 200
        assert "旧内容" in attached.text and "[DONE]" in attached.text

        # 没有回合时 cancel 也必须成功（只打标记）
        cancelled = await client.post("/v1/sessions/idle/cancel")
        assert cancelled.status_code == 200 and cancelled.json()["ok"] is True
        assert await bus.is_cancelled("idle") is True


async def test_host_kit_run_events_and_healthz():
    bus = LocalTurnBus()
    agent = _agent()
    app = _build_app(agent, bus)

    async with _client(app) as client:
        assert (await client.get("/v1/healthz")).json() == {"status": "ok"}
        run = await client.get("/v1/runs/nope")
        assert run.status_code == 200 and run.json()["events"] == []


# ---------- 支付确认卡 -> 审批落库 ----------
async def test_payment_card_persists_pending_approval():
    from shop_agent import ExecutionContext, RunState, ports_for_store

    store = MemoryStore()
    ctx = ExecutionContext(
        session_id="s-pay", user_ref="u1", tenant="t1", owner="t1:u1", run_id="r1",
        approval=ports_for_store(store).approval,
    )
    state = RunState(
        messages=[],
        user_text="结算",
        extra={
            "tool_results": [
                {
                    "ok": True,
                    "name": "checkout",
                    "data": {
                        "batch_id": 9,
                        "batch_no": "B9",
                        "total_yuan": 12,
                        "child_orders": [{"order_id": 1, "total_yuan": 12}],
                    },
                }
            ]
        },
    )
    blocks = await EcommercePack(payment_secret="test-secret").after_run(ctx, state)
    payments = [b for b in blocks if getattr(b, "card_type", "") == "payment"]
    assert payments, blocks

    approval_id = payments[0].data["approval_id"]
    assert approval_id and payments[0].data["confirm_token"]
    row = await store.get_approval_by_nonce(approval_id, owner="t1:u1")
    assert row is not None and row["status"] == "pending", row
    assert row["kind"] == "payment" and row["payload"]["batch_ids"] == ["9"], row
    # 归属不符取不到
    assert await store.get_approval_by_nonce(approval_id, owner="t1:other") is None

    assert await store.decide_approval(approval_id, "approved", decided_by="u1") is True
    assert (await store.get_approval_by_nonce(approval_id))["status"] == "approved"
    # 已决策的不能再改
    assert await store.decide_approval(approval_id, "rejected") is False