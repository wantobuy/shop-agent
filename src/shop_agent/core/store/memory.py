"""内存会话存储：默认实现，零依赖，进程重启即清空。"""
from __future__ import annotations

import time
from typing import Any

from .base import Message, SessionMeta, assert_owner


class MemoryStore:
    def __init__(self, owner_check: bool = True) -> None:
        self.owner_check = owner_check
        self._data: dict[str, list[Message]] = {}
        self._meta: dict[str, SessionMeta] = {}
        # 执行态快照：与 SqlStore 同构，本地无 Postgres 时免模型接口也能读写
        self._state: dict[str, dict[str, Any]] = {}
        # 审批：与 SqlStore 同构，本地开发也能走完「发起 -> 决定」流程
        self._approvals: dict[str, dict[str, Any]] = {}

    async def load(self, session_id: str, owner: str | None = None) -> list[Message]:
        meta = self._meta.get(session_id)
        assert_owner(session_id, meta.owner if meta else None, owner, self.owner_check)
        return list(self._data.get(session_id, []))

    async def append(
        self,
        session_id: str,
        messages: list[Message],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        meta = self._meta.get(session_id) or SessionMeta(session_id=session_id)
        assert_owner(session_id, meta.owner, owner, self.owner_check)
        self._data.setdefault(session_id, []).extend(messages)
        meta.updated_at = time.time()
        if tenant:
            meta.tenant = tenant
        if owner and not meta.owner:
            meta.owner = owner
        if not meta.title:
            first_user = next((m for m in messages if m.role == "user"), None)
            if first_user:
                meta.title = first_user.content[:30]
        self._meta[session_id] = meta

    async def list_sessions(
        self,
        tenant: str | None = None,
        owner: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[SessionMeta]:
        metas = list(self._meta.values())
        if tenant is not None:
            metas = [m for m in metas if m.tenant == tenant]
        if owner is not None:
            metas = [m for m in metas if m.owner == owner]
        metas.sort(key=lambda m: m.updated_at, reverse=True)
        return metas[max(0, offset): max(0, offset) + max(0, limit)]

    async def delete(self, session_id: str, owner: str | None = None) -> None:
        meta = self._meta.get(session_id)
        assert_owner(session_id, meta.owner if meta else None, owner, self.owner_check)
        self._data.pop(session_id, None)
        self._meta.pop(session_id, None)
        self._state.pop(session_id, None)

    async def rename(self, session_id: str, title: str, owner: str | None = None) -> bool:
        meta = self._meta.get(session_id)
        if meta is None:
            return False
        assert_owner(session_id, meta.owner, owner, self.owner_check)
        meta.title = title
        return True

    # ---------- 执行态快照 ----------
    async def load_state(self, session_id: str) -> dict[str, Any]:
        return dict(self._state.get(session_id) or {})

    async def save_state(
        self,
        session_id: str,
        state: dict[str, Any],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        self._state[session_id] = dict(state or {})
        meta = self._meta.get(session_id) or SessionMeta(session_id=session_id)
        if tenant:
            meta.tenant = tenant
        if owner and not meta.owner:
            meta.owner = owner
        # 与 SqlStore 对齐：会话类型来自 state 快照
        if state.get("session_type"):
            meta.session_type = str(state["session_type"])
        meta.updated_at = time.time()
        self._meta[session_id] = meta

    # ---------- 审批 ----------
    async def save_approval(
        self,
        approval_id: str,
        run_id: str | None,
        kind: str,
        title: str = "",
        payload: dict[str, Any] | None = None,
        status: str = "pending",
        nonce: str | None = None,
        owner: str | None = None,
        expires_in: int | None = None,
    ) -> None:
        self._approvals[approval_id] = {
            "approval_id": approval_id,
            "run_id": run_id,
            "kind": kind,
            "title": title,
            "payload": dict(payload or {}),
            "status": status,
            "nonce": nonce or approval_id,
            "owner": owner,
            "decided_by": None,
            "expires_at": (time.time() + expires_in) if expires_in else None,
        }

    async def get_approval_by_nonce(
        self, nonce: str, owner: str | None = None
    ) -> dict[str, Any] | None:
        for row in self._approvals.values():
            if row["nonce"] != nonce:
                continue
            if owner and row["owner"] and row["owner"] != owner:
                return None
            return dict(row)
        return None

    async def decide_approval(
        self, approval_id: str, status: str, decided_by: str | None = None
    ) -> bool:
        row = self._approvals.get(approval_id)
        if row is None or row["status"] != "pending":
            return False
        row["status"] = status
        row["decided_by"] = decided_by
        return True

    async def prune_tool_traces(self, session_id: str, keep_turns: int = 4) -> int:
        """与 SqlStore 相同语义：只保留最近 keep_turns 轮的工具痕迹。"""
        messages = self._data.get(session_id)
        if not messages:
            return 0
        users = [i for i, m in enumerate(messages) if m.role == "user"]
        if len(users) <= keep_turns:
            return 0
        cut = users[-keep_turns]
        kept: list[Message] = []
        removed = 0
        for idx, msg in enumerate(messages):
            is_trace = msg.role == "tool" or (msg.role == "assistant" and msg.tool_calls)
            if is_trace and idx < cut:
                removed += 1
                continue
            kept.append(msg)
        if removed:
            self._data[session_id] = kept
        return removed
