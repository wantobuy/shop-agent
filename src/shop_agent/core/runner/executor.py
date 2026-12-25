"""范式分发：把 plan="auto|none|react|plan_execute" 映射到具体实现。"""
from __future__ import annotations

from typing import AsyncIterator

from ..context import ExecutionContext
from ..protocol import AgentEvent
from .base import Paradigm, RunState


class Executor:
    def __init__(
        self,
        runners: dict[str, Paradigm],
        default: str = "react",
        auto_with_tools: str = "react",
        auto_without_tools: str = "none",
    ) -> None:
        self.runners = runners
        self.default = default
        self.auto_with_tools = auto_with_tools
        self.auto_without_tools = auto_without_tools

    def pick(self, requested: str | None, has_tools: bool) -> Paradigm:
        name = (requested or self.default).strip()
        if name == "auto":
            name = self.auto_with_tools if has_tools else self.auto_without_tools
        runner = self.runners.get(name)
        if runner is None:
            raise ValueError(f"unknown paradigm: {name!r}，可选 {sorted(self.runners)}")
        return runner

    async def run(
        self,
        ctx: ExecutionContext,
        state: RunState,
        requested: str | None = None,
        has_tools: bool = False,
    ) -> AsyncIterator[AgentEvent]:
        runner = self.pick(requested, has_tools)
        async for event in runner.run(ctx, state):
            yield event
