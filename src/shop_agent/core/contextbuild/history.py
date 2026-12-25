"""历史窗口：控制上下文长度，策略可换。"""
from __future__ import annotations

from dataclasses import dataclass

from ..store.base import Message


@dataclass
class HistoryWindow:
    max_turns: int = 20      # 一轮 = 一问一答
    strategy: str = "truncate"  # truncate | none

    def apply(self, messages: list[Message]) -> list[Message]:
        if self.strategy == "none" or self.max_turns <= 0:
            return list(messages)
        return list(messages[-self.max_turns * 2:])
