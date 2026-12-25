"""AgentEvent / Block：框架与前端之间的唯一通信契约。

设计约束（刻意不开放）：
- 事件 type 的枚举固定，前端只按这几种类型分支；
- 卡片内容自由（card_type + data 由插件声明），但一律装在 Block 里；
- 所有事件必须能 `to_wire()` 成 JSON，SSE / WebSocket / 函数调用共用。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar, Union

PROTOCOL_VERSION = 1


# ---------- Block：富内容 ----------
@dataclass
class Block:
    """一条富内容块。kind=card 时 card_type/data 由插件定义。"""

    kind: str  # text | image | card | action
    data: dict[str, Any] = field(default_factory=dict)
    card_type: str | None = None
    v: int = PROTOCOL_VERSION

    def to_wire(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "v": self.v, "data": self.data}
        if self.card_type:
            out["card_type"] = self.card_type
        return out


@dataclass
class Action:
    """卡片上的按钮。点击后以 action block 的形式回传给 agent。"""

    id: str
    label: str
    kind: str = "button"  # button | link | submit
    payload: dict[str, Any] = field(default_factory=dict)


# ---------- 事件 ----------
@dataclass
class TextDelta:
    type: ClassVar[str] = "text.delta"
    text: str = ""
    v: int = PROTOCOL_VERSION


@dataclass
class BlockEvent:
    type: ClassVar[str] = "block"
    block: Block = field(default_factory=lambda: Block(kind="text"))
    v: int = PROTOCOL_VERSION


@dataclass
class ToolStart:
    type: ClassVar[str] = "tool.start"
    id: str = ""
    name: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    v: int = PROTOCOL_VERSION


@dataclass
class ToolEnd:
    type: ClassVar[str] = "tool.end"
    id: str = ""
    name: str = ""
    ok: bool = True
    preview: str = ""
    error: str | None = None
    v: int = PROTOCOL_VERSION


@dataclass
class Done:
    type: ClassVar[str] = "done"
    reason: str = "stop"  # stop | max_turns | error
    usage: dict[str, Any] = field(default_factory=dict)
    v: int = PROTOCOL_VERSION


@dataclass
class ErrorEvent:
    type: ClassVar[str] = "error"
    code: str = "internal_error"
    message: str = ""
    v: int = PROTOCOL_VERSION


# ---------- 过程类事件（只增不改，前端可忽略未知类型）----------
@dataclass
class SessionStarted:
    """回合首帧：前端据此绑定会话、补回用户消息（断线重连也靠它）。"""

    type: ClassVar[str] = "session.started"
    session_id: str = ""
    run_id: str = ""
    skill: str = ""
    paradigm: str = ""
    message: str = ""
    v: int = PROTOCOL_VERSION


@dataclass
class StateEvent:
    """回合收尾的会话快照：驱动购物车/订单/地址簿等会话级 UI，不带完整消息。"""

    type: ClassVar[str] = "state"
    snapshot: dict[str, Any] = field(default_factory=dict)
    v: int = PROTOCOL_VERSION


@dataclass
class Thinking:
    type: ClassVar[str] = "thinking"
    text: str = ""
    v: int = PROTOCOL_VERSION


@dataclass
class Route:
    type: ClassVar[str] = "route"
    intent: str = ""
    skill: str = ""
    paradigm: str = ""
    max_turns: int = 0
    risk_level: str = ""
    confidence: float = 0.0
    reason: str = ""
    v: int = PROTOCOL_VERSION


@dataclass
class Plan:
    type: ClassVar[str] = "plan"
    run_id: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    status: str = "created"  # created | running | paused | done | failed
    v: int = PROTOCOL_VERSION


@dataclass
class Task:
    type: ClassVar[str] = "task"
    run_id: str = ""
    status: str = ""       # pending | running | success | failed | cancelled
    progress: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)
    v: int = PROTOCOL_VERSION


@dataclass
class Approval:
    """需要人工确认（支付、退款、大额下单）。"""

    type: ClassVar[str] = "approval"
    approval_id: str = ""
    kind: str = ""         # payment | refund | checkout
    title: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # pending | approved | rejected | expired
    v: int = PROTOCOL_VERSION


AgentEvent = Union[
    TextDelta,
    BlockEvent,
    ToolStart,
    ToolEnd,
    SessionStarted,
    StateEvent,
    Thinking,
    Route,
    Plan,
    Task,
    Approval,
    Done,
    ErrorEvent,
]


def to_wire(event: AgentEvent) -> dict[str, Any]:
    """统一序列化。任何新增事件都必须在这里登记，避免前端漏字段。"""
    if isinstance(event, TextDelta):
        return {"type": event.type, "v": event.v, "text": event.text}
    if isinstance(event, BlockEvent):
        return {"type": event.type, "v": event.v, "block": event.block.to_wire()}
    if isinstance(event, ToolStart):
        return {"type": event.type, "v": event.v, "id": event.id, "name": event.name, "args": event.args}
    if isinstance(event, ToolEnd):
        return {
            "type": event.type,
            "v": event.v,
            "id": event.id,
            "name": event.name,
            "ok": event.ok,
            "preview": event.preview,
            "error": event.error,
        }
    if isinstance(event, Done):
        return {"type": event.type, "v": event.v, "reason": event.reason, "usage": event.usage}
    if isinstance(event, ErrorEvent):
        return {"type": event.type, "v": event.v, "code": event.code, "message": event.message}
    if isinstance(event, SessionStarted):
        return {
            "type": event.type,
            "v": event.v,
            "session_id": event.session_id,
            "run_id": event.run_id,
            "skill": event.skill,
            "paradigm": event.paradigm,
            "message": event.message,
        }
    if isinstance(event, StateEvent):
        return {"type": event.type, "v": event.v, "snapshot": event.snapshot}
    if isinstance(event, Thinking):
        return {"type": event.type, "v": event.v, "text": event.text}
    if isinstance(event, Route):
        return {
            "type": event.type,
            "v": event.v,
            "intent": event.intent,
            "skill": event.skill,
            "paradigm": event.paradigm,
            "max_turns": event.max_turns,
            "risk_level": event.risk_level,
            "confidence": event.confidence,
            "reason": event.reason,
        }
    if isinstance(event, Plan):
        return {
            "type": event.type,
            "v": event.v,
            "run_id": event.run_id,
            "steps": event.steps,
            "status": event.status,
        }
    if isinstance(event, Task):
        return {
            "type": event.type,
            "v": event.v,
            "run_id": event.run_id,
            "status": event.status,
            "progress": event.progress,
            "detail": event.detail,
        }
    if isinstance(event, Approval):
        return {
            "type": event.type,
            "v": event.v,
            "approval_id": event.approval_id,
            "kind": event.kind,
            "title": event.title,
            "payload": event.payload,
            "status": event.status,
        }
    raise TypeError(f"unknown event: {type(event)!r}")
