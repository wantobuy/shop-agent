"""REST + SSE 路由：会话 CRUD、发消息、卡片按钮回调。"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from ...core.store.base import new_session_id
from .schema import ActionIn, MessageOut, SendMessageIn, SessionOut
from .sse import event_stream

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",  # 关闭 Nginx 缓冲，否则流式会攒成一坨
}


def create_router(agent: Any, prefix: str = "/v1") -> APIRouter:
    router = APIRouter(prefix=prefix, tags=["shop-agent"])

    @router.post("/sessions", response_model=dict)
    async def create_session() -> dict[str, str]:
        return {"session_id": new_session_id()}

    @router.get("/sessions", response_model=list[SessionOut])
    async def list_sessions(tenant: str | None = None) -> list[Any]:
        metas = await agent.store.list_sessions(tenant)
        return [SessionOut(**meta.__dict__) for meta in metas]

    @router.get("/sessions/{session_id}", response_model=list[MessageOut])
    async def get_session(session_id: str) -> list[Any]:
        messages = await agent.store.load(session_id)
        return [
            MessageOut(role=m.role, content=m.content, blocks=m.blocks, ts=m.ts) for m in messages
        ]

    @router.delete("/sessions/{session_id}", response_model=dict)
    async def delete_session(session_id: str) -> dict[str, bool]:
        await agent.store.delete(session_id)
        return {"ok": True}

    @router.post("/messages")
    async def send_message(body: SendMessageIn) -> StreamingResponse:
        session_id = body.session_id or new_session_id()
        stream = event_stream(
            agent,
            session_id,
            body.text,
            user_ref=body.user_ref,
            tenant=body.tenant,
            headers=body.headers,
        )
        return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)

    @router.post("/actions")
    async def send_action(body: ActionIn) -> StreamingResponse:
        """卡片按钮回调：转成一条用户消息，复用同一条链路。"""
        text = (
            f"[用户点击了卡片按钮] action_id={body.action_id} "
            f"payload={json.dumps(body.payload, ensure_ascii=False)}"
        )
        stream = event_stream(
            agent,
            body.session_id,
            text,
            user_ref=body.user_ref,
            tenant=body.tenant,
        )
        return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)

    @router.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return router


def ensure_session(body_session_id: str) -> str:
    if not body_session_id:
        raise HTTPException(status_code=400, detail="session_id 不能为空")
    return body_session_id
