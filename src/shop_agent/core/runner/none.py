"""纯对话范式：不绑定工具，最低成本的一档。"""
from __future__ import annotations

from typing import Any, AsyncIterator

from ..context import ExecutionContext
from ..protocol import AgentEvent, Done, ErrorEvent, TextDelta
from .base import RunState, message_text


class NoneRunner:
    name = "none"

    def __init__(self, llm: Any) -> None:
        self.llm = llm

    async def run(self, ctx: ExecutionContext, state: RunState) -> AsyncIterator[AgentEvent]:
        try:
            async for chunk in self.llm.astream(state.messages):
                text = message_text(chunk)
                if text:
                    yield TextDelta(text=text)
        except Exception as exc:
            yield ErrorEvent(code=type(exc).__name__, message=str(exc))
            yield Done(reason="error")
            return
        yield Done(reason="stop")
