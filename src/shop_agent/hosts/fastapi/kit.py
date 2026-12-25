"""生产级宿主装配：对话生命周期一次给全。

与 router.py 的分工：
- router.py：4 个极简端点，够跑 demo；
- 本模块：回合租约、断线重连（attach）、停止、会话 CRUD、run 回放、审批决定。

宿主只需要提供三样东西，其余都由这里接管：
    agent_factory: () -> Awaitable[ShopAgent]
    auth:          FastAPI 依赖，返回 principal（可选，默认信任 body）
    identity:      principal -> {user_ref, tenant, owner}（可选，默认按 user_id/agent_code 拼）

机制（租约 / 缓冲 / 跟随 / 停止）在 turns.TurnManager，自定义宿主可以只复用它、自己定义路由。
"""
from __future__ import annotations

import logging
from contextlib import suppress
from typing import Any, AsyncIterator, Awaitable, Callable

from pydantic import BaseModel, Field

from fastapi import Depends, HTTPException
from fastapi.responses import StreamingResponse

from ...core.store.base import SessionOwnershipError, new_session_id
from .router import SSE_HEADERS
from .turns import TurnBusy, TurnManager, sse

logger = logging.getLogger("shop_agent.host")

Identity = Callable[[Any], dict[str, Any]]
AgentFactory = Callable[[], Awaitable[Any]]


class ChatIn(BaseModel):
    session_id: str | None = None
    message: str = Field(..., min_length=1)
    user_ref: str | None = None
    tenant: str | None = None
    context: dict[str, Any] | None = None
    plan: str | None = None


class RenameIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


class DecideIn(BaseModel):
    status: str = Field(..., description="approved / rejected")
    decided_by: str | None = None


def install_agent_api(
    app: Any,
    agent_factory: AgentFactory,
    *,
    prefix: str = "/v1",
    auth: Any = None,
    identity: Identity | None = None,
    turn_bus: Any = None,
    lease_ttl: int = 300,
    heartbeat: float = 15.0,
    buffer_limit: int = 4000,
    turns: TurnManager | None = None,
) -> None:
    """把生产级对话端点挂到 app 上。"""
    manager = turns or TurnManager(
        turn_bus, lease_ttl=lease_ttl, heartbeat=heartbeat, buffer_limit=buffer_limit
    )

    async def _anonymous() -> Any:
        return None

    dep = auth or _anonymous

    def _ident(principal: Any, body: Any) -> dict[str, Any]:
        if identity is not None:
            info = identity(principal) or {}
        elif principal is None:
            info = {
                "user_ref": getattr(body, "user_ref", None),
                "tenant": getattr(body, "tenant", None),
            }
        else:
            info = {
                "user_ref": getattr(principal, "user_ref", None)
                or getattr(principal, "user_id", None)
                or getattr(principal, "sub", None),
                "tenant": getattr(principal, "agent_code", None)
                or getattr(principal, "tenant", None),
            }
        tenant, user_ref = info.get("tenant"), info.get("user_ref")
        owner = info.get("owner") or (f"{tenant}:{user_ref}" if tenant and user_ref else None)
        return {"user_ref": user_ref, "tenant": tenant, "owner": owner}

    async def _replay(events: list[dict[str, Any]]) -> AsyncIterator[str]:
        for wire in events:
            yield sse(wire)
        yield sse("[DONE]")

    # ---------- 对话 ----------
    @app.post(f"{prefix}/chat/stream")
    async def chat_stream(body: ChatIn, principal: Any = Depends(dep)) -> StreamingResponse:
        agent = await agent_factory()
        session_id = body.session_id or new_session_id()
        ident = _ident(principal, body)
        try:
            turn = await manager.start(
                agent,
                session_id,
                body.message,
                user_ref=ident["user_ref"],
                tenant=ident["tenant"],
                owner=ident["owner"],
                plan=body.plan,
                context=body.context,
            )
        except TurnBusy as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "session_busy", "message": str(exc)},
            )
        return StreamingResponse(
            manager.follow(turn), media_type="text/event-stream", headers=SSE_HEADERS
        )

    @app.get(f"{prefix}/sessions/{{session_id}}/attach")
    async def attach(
        session_id: str, last_id: str = "0", principal: Any = Depends(dep)
    ) -> StreamingResponse:
        """断线重连：本地有活跃回合就继续跟随，否则回放 turn bus 里的事件。"""
        turn = manager.get(session_id)
        if turn is not None:
            return StreamingResponse(
                manager.follow(turn), media_type="text/event-stream", headers=SSE_HEADERS
            )
        agent = await agent_factory()
        events = await manager.replay(agent, session_id, last_id)
        return StreamingResponse(
            _replay(events), media_type="text/event-stream", headers=SSE_HEADERS
        )

    @app.post(f"{prefix}/sessions/{{session_id}}/cancel")
    async def cancel(session_id: str, principal: Any = Depends(dep)) -> dict[str, Any]:
        agent = await agent_factory()
        cancelled = await manager.cancel(session_id, agent)
        return {"ok": True, "cancelled": cancelled}

    # ---------- 会话 ----------
    @app.get(f"{prefix}/sessions")
    async def list_sessions(
        limit: int = 100, offset: int = 0, principal: Any = Depends(dep)
    ) -> list[dict[str, Any]]:
        agent = await agent_factory()
        ident = _ident(principal, None)
        metas = await agent.store.list_sessions(
            ident["tenant"], owner=ident["owner"], limit=limit, offset=offset
        )
        return [
            {
                "session_id": m.session_id,
                "title": m.title,
                "tenant": m.tenant,
                "session_type": m.session_type,
                "updated_at": m.updated_at,
                "metadata": m.metadata,
            }
            for m in metas
        ]

    @app.get(f"{prefix}/sessions/{{session_id}}")
    async def get_session(session_id: str, principal: Any = Depends(dep)) -> dict[str, Any]:
        agent = await agent_factory()
        ident = _ident(principal, None)
        store = agent.store
        try:
            messages = await store.load(session_id, owner=ident["owner"])
        except SessionOwnershipError as exc:
            raise HTTPException(status_code=403, detail={"code": "forbidden", "message": str(exc)})
        loader = getattr(store, "load_state", None)
        state = await loader(session_id) if loader is not None else {}
        lister = getattr(store, "list_runs", None)
        runs = await lister(session_id, limit=20) if lister is not None else []
        metas = await store.list_sessions(limit=100, owner=ident["owner"])
        title = next((m.title for m in metas if m.session_id == session_id), "")
        return {
            "session_id": session_id,
            "session_type": (state or {}).get("session_type", ""),
            "title": title,
            "state": {**(state or {}), "session_id": session_id},
            "messages": [m.to_dict() for m in messages],
            "runs": runs,
        }

    @app.patch(f"{prefix}/sessions/{{session_id}}")
    async def rename_session(
        session_id: str, body: RenameIn, principal: Any = Depends(dep)
    ) -> dict[str, Any]:
        agent = await agent_factory()
        ident = _ident(principal, None)
        done = await agent.store.rename(session_id, body.title, owner=ident["owner"])
        if not done:
            raise HTTPException(status_code=404, detail={"code": "not_found", "message": "会话不存在"})
        return {"ok": True, "session_id": session_id, "title": body.title}

    @app.delete(f"{prefix}/sessions/{{session_id}}")
    async def delete_session(session_id: str, principal: Any = Depends(dep)) -> dict[str, bool]:
        agent = await agent_factory()
        ident = _ident(principal, None)
        try:
            await agent.store.delete(session_id, owner=ident["owner"])
        except SessionOwnershipError as exc:
            raise HTTPException(status_code=403, detail={"code": "forbidden", "message": str(exc)})
        return {"ok": True}

    # ---------- 运行回放 / 审批 ----------
    @app.get(f"{prefix}/runs/{{run_id}}")
    async def run_events(run_id: str) -> dict[str, Any]:
        agent = await agent_factory()
        loader = getattr(agent.store, "load_events", None)
        events = await loader(run_id) if loader is not None else []
        if not events:
            with suppress(Exception):
                events = await agent.ports.run_store.load(run_id)
        return {"run_id": run_id, "events": events}

    @app.get(f"{prefix}/approvals/{{nonce}}")
    async def get_approval(nonce: str, principal: Any = Depends(dep)) -> dict[str, Any]:
        agent = await agent_factory()
        ident = _ident(principal, None)
        loader = getattr(agent.store, "get_approval_by_nonce", None)
        row = await loader(nonce, owner=ident["owner"]) if loader is not None else None
        if not row:
            raise HTTPException(status_code=404, detail={"code": "not_found", "message": "审批不存在"})
        return row

    @app.post(f"{prefix}/approvals/{{approval_id}}/decide")
    async def decide_approval(
        approval_id: str, body: DecideIn, principal: Any = Depends(dep)
    ) -> dict[str, Any]:
        agent = await agent_factory()
        decider = getattr(agent.store, "decide_approval", None)
        if decider is None:
            raise HTTPException(
                status_code=501, detail={"code": "unsupported", "message": "当前存储不支持审批"}
            )
        ident = _ident(principal, None)
        done = await decider(
            approval_id, body.status, decided_by=body.decided_by or ident["user_ref"]
        )
        if not done:
            raise HTTPException(status_code=404, detail={"code": "not_found", "message": "审批不存在"})
        return {"ok": True, "approval_id": approval_id, "status": body.status}

    @app.get(f"{prefix}/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}