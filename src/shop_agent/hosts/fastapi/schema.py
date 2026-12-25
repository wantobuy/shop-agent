from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SendMessageIn(BaseModel):
    session_id: str = ""
    text: str
    user_ref: str | None = None
    tenant: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)


class ActionIn(BaseModel):
    session_id: str
    action_id: str
    payload: dict[str, Any] = Field(default_factory=dict)
    user_ref: str | None = None
    tenant: str | None = None


class SessionOut(BaseModel):
    session_id: str
    title: str = ""
    tenant: str | None = None
    updated_at: float = 0


class MessageOut(BaseModel):
    role: str
    content: str = ""
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    ts: float = 0
