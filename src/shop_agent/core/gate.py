"""上游闸门：限制 LLM 与工具类调用的并发，防止单轮多搜索打爆上游。

用法：
    gate = UpstreamGate(llm=8, tool=16, search=4)
    pipeline = ToolPipeline(toolset, gate=gate)
    loop = LoopRunner(llm, pipeline, gate=gate)
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator


class UpstreamGate:
    def __init__(self, llm: int = 8, tool: int = 16, search: int = 4, search_prefixes: tuple[str, ...] = ("search", "product_search")) -> None:
        self._llm = asyncio.Semaphore(max(1, llm))
        self._tool = asyncio.Semaphore(max(1, tool))
        self._search = asyncio.Semaphore(max(1, search))
        self._search_prefixes = search_prefixes
        self._stats = {"llm": 0, "tool": 0, "search": 0}

    def is_search(self, name: str) -> bool:
        return any(name.startswith(p) for p in self._search_prefixes)

    @asynccontextmanager
    async def llm(self) -> AsyncIterator[None]:
        async with self._llm:
            self._stats["llm"] += 1
            try:
                yield
            finally:
                self._stats["llm"] -= 1

    @asynccontextmanager
    async def tool(self, name: str = "") -> AsyncIterator[None]:
        if self.is_search(name):
            async with self._search:
                self._stats["search"] += 1
                try:
                    yield
                finally:
                    self._stats["search"] -= 1
        else:
            async with self._tool:
                self._stats["tool"] += 1
                try:
                    yield
                finally:
                    self._stats["tool"] -= 1

    def stats(self) -> dict[str, int]:
        return dict(self._stats)
