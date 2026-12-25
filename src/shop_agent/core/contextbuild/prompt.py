"""Prompt 分层：平台 → 租户 → 技能 → 领域包，逐层拼接而不是写死字符串。"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from ..context import ExecutionContext


@runtime_checkable
class PromptPart(Protocol):
    def render(self, ctx: ExecutionContext) -> str: ...


class TextPart:
    def __init__(self, text: str) -> None:
        self.text = text

    def render(self, ctx: ExecutionContext) -> str:
        return self.text


class FilePart:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def render(self, ctx: ExecutionContext) -> str:
        if not self.path.exists():
            return ""
        return self.path.read_text(encoding="utf-8").strip()


class CallablePart:
    def __init__(self, fn) -> None:
        self.fn = fn

    def render(self, ctx: ExecutionContext) -> str:
        return str(self.fn(ctx) or "")


class PromptStack:
    def __init__(self, parts: list[str | PromptPart] | None = None) -> None:
        self.parts: list[PromptPart] = [
            p if isinstance(p, PromptPart) or hasattr(p, "render") else TextPart(str(p))
            for p in (parts or [])
        ]

    def add(self, part: str | PromptPart) -> "PromptStack":
        self.parts.append(part if hasattr(part, "render") else TextPart(str(part)))
        return self

    def render(self, ctx: ExecutionContext) -> str:
        chunks = [p.render(ctx).strip() for p in self.parts]
        return "\n\n".join(c for c in chunks if c)
