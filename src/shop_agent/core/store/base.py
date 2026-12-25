"""会话存储端口 + 内置实现（memory / file）。

只要求 4 个方法，第三方实现（redis / postgres / 业务表）照此扩展即可。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class Message:
    role: str                             # user | assistant | system | tool
    content: str = ""
    blocks: list[dict[str, Any]] = field(default_factory=list)  # 富内容（卡片等）
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_call_id: str | None = None
    ts: float = field(default_factory=time.time)
    run_id: str | None = None             # 所属回合，历史回放时按 run 取过程事件

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"role": self.role, "content": self.content, "ts": self.ts}
        if self.blocks:
            out["blocks"] = self.blocks
        if self.tool_calls:
            out["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            out["tool_call_id"] = self.tool_call_id
        if self.run_id:
            out["run_id"] = self.run_id
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        return cls(
            role=data.get("role", "user"),
            content=data.get("content", ""),
            blocks=data.get("blocks") or [],
            tool_calls=data.get("tool_calls") or [],
            tool_call_id=data.get("tool_call_id"),
            ts=data.get("ts") or time.time(),
            run_id=data.get("run_id"),
        )


@dataclass
class SessionMeta:
    session_id: str
    title: str = ""
    tenant: str | None = None
    owner: str | None = None          # 归属：一般由服务层拼成 "{agent_code}:{user_ref}"
    updated_at: float = field(default_factory=time.time)
    # 会话类型（agent / support 等）：来自 state 快照，存储层不解释，宿主自行约定
    session_type: str = ""
    # 宿主自定义元信息（客服会话的 conversation_id 等），存储层原样透传
    metadata: dict[str, Any] = field(default_factory=dict)


class SessionOwnershipError(Exception):
    """会话归属不匹配：session 不属于当前调用方。"""


def assert_owner(
    session_id: str, stored: str | None, owner: str | None, enabled: bool = True
) -> None:
    """归属校验的唯一实现：开关关、任一方为空、或一致时都放行。

    开发者场景可以传 owner=None 或把 owner_check 关掉，不做任何限制。
    """
    if not enabled or not owner or not stored:
        return
    if stored != owner:
        raise SessionOwnershipError(f"session {session_id} 不属于 {owner}")


@runtime_checkable
class SessionStore(Protocol):
    async def load(self, session_id: str, owner: str | None = None) -> list[Message]: ...

    async def append(
        self,
        session_id: str,
        messages: list[Message],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None: ...

    async def list_sessions(
        self,
        tenant: str | None = None,
        owner: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[SessionMeta]: ...

    async def delete(self, session_id: str, owner: str | None = None) -> None: ...

    async def rename(self, session_id: str, title: str, owner: str | None = None) -> bool: ...


@runtime_checkable
class StatefulStore(Protocol):
    """会话级执行态快照（购物车 / 待支付 / 地址簿 / session_type）。

    与 SessionStore 分开：只存消息的存储不必实现，但免模型接口（结算、客服会话）
    与前端浮层状态依赖它；CachedStore 负责把调用代理到权威存储。
    """

    async def load_state(self, session_id: str) -> dict[str, Any]: ...

    async def save_state(
        self,
        session_id: str,
        state: dict[str, Any],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None: ...


def has_state(store: Any) -> bool:
    """运行时判断存储是否支持执行态快照（不依赖 isinstance，鸭子类型也认）。"""
    return all(callable(getattr(store, name, None)) for name in ("load_state", "save_state"))


def new_session_id() -> str:
    return uuid.uuid4().hex[:16]
