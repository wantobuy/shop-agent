"""测试与示例用的脚本化模型：不需要 API Key 就能验证整条链路。"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import Field


def ai_text(text: str) -> AIMessage:
    return AIMessage(content=text)


def ai_tool(name: str, args: dict[str, Any] | None = None, call_id: str = "call_1") -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args or {}, "id": call_id, "type": "tool_call"}],
    )


class ScriptedChatModel(BaseChatModel):
    """按脚本逐轮返回的模型：第 N 次调用返回 script[N]。"""

    script: list[AIMessage] = Field(default_factory=list)
    cursor: int = 0
    model_config = {"arbitrary_types_allowed": True}

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        """脚本模型按预设返回，不需要真实绑定 schema。"""
        return self

    def _next(self) -> AIMessage:
        if not self.script:
            return AIMessage(content="")
        message = self.script[min(self.cursor, len(self.script) - 1)]
        self.cursor += 1
        return message

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:  # type: ignore[override]
        return ChatResult(generations=[ChatGeneration(message=self._next())])

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):  # type: ignore[override]
        message = self._next()
        text = message.content if isinstance(message.content, str) else ""
        for char in text:
            yield ChatGenerationChunk(message=AIMessageChunk(content=char))
        if message.tool_calls:
            chunks = [
                {
                    "name": call["name"],
                    "args": json.dumps(call.get("args") or {}, ensure_ascii=False),
                    "id": call.get("id") or f"call_{i}",
                    "index": i,
                }
                for i, call in enumerate(message.tool_calls)
            ]
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=chunks))
        if not text and not message.tool_calls:
            yield ChatGenerationChunk(message=AIMessageChunk(content=""))


def scripted(*messages: AIMessage) -> ScriptedChatModel:
    return ScriptedChatModel(script=list(messages))
