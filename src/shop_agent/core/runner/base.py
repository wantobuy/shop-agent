"""范式基类：推理策略是插件，不是内核。想改循环语义就实现这个接口。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol, runtime_checkable

from ..context import ExecutionContext
from ..protocol import AgentEvent


@dataclass
class RunState:
    """一轮对话的输入输出载体。messages 用 langchain 消息对象。"""

    messages: list[Any]
    user_text: str = ""
    blocks: list[dict[str, Any]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Paradigm(Protocol):
    name: str

    def run(self, ctx: ExecutionContext, state: RunState) -> AsyncIterator[AgentEvent]: ...


def message_text(chunk: Any) -> str:
    """从 AIMessageChunk 里取出文本，兼容 str 和 content block 列表。"""
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "".join(parts)
    return ""


def message_reasoning(chunk: Any) -> str:
    """取出思考增量：vLLM / DeepSeek 的 reasoning_content，或标准 reasoning block。

    thinking 阶段不产出 content，若不透出前端就会看到长时间「没有反应」。
    """
    kwargs = getattr(chunk, "additional_kwargs", None) or {}
    for key in ("reasoning_content", "reasoning"):
        value = kwargs.get(key)
        if isinstance(value, str) and value:
            return value
    content = getattr(chunk, "content", "")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("reasoning", "thinking"):
                parts.append(str(item.get("text") or item.get("reasoning") or ""))
        return "".join(parts)
    return ""
