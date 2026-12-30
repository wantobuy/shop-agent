"""工具注册：把任意来源（MCP / OpenAPI / 本地函数）收敛成 ToolSet。

ToolSpec 是框架内唯一的工具形态，不再区分来源。
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any, Callable, Protocol, runtime_checkable

EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


@dataclass
class ToolSpec:
    name: str
    description: str = ""
    parameters: dict[str, Any] = field(default_factory=lambda: dict(EMPTY_SCHEMA))
    fn: Callable[[dict[str, Any]], Any] | None = None
    # 工具返回后自动沉淀进本轮上下文的提取器：
    # fn(result_data) -> dict（如 {"recent_products": [...]}），由 pack 提供，
    # 框架在每次成功工具调用后合并进 ctx.scratch["context"]。
    context_extract: Callable[[Any], dict[str, Any]] | None = None

    async def invoke(self, args: dict[str, Any], ctx: Any = None) -> Any:
        """fn 可以是 (args) 或 (args, ctx)；后者用于按租户动态取鉴权头等。"""
        if self.fn is None:
            raise RuntimeError(f"tool {self.name!r} has no callable")
        try:
            params = inspect.signature(self.fn).parameters
            takes_ctx = len(params) >= 2
        except (TypeError, ValueError):
            takes_ctx = False
        result = self.fn(args or {}, ctx) if takes_ctx else self.fn(args or {})
        if inspect.isawaitable(result):
            return await result
        return result


@runtime_checkable
class ToolSource(Protocol):
    """任何工具来源只需实现这一件事。"""

    async def list_tools(self) -> list[ToolSpec]: ...


class ToolSet:
    def __init__(self, specs: list[ToolSpec] | None = None) -> None:
        self._specs: dict[str, ToolSpec] = {s.name: s for s in (specs or [])}

    def __len__(self) -> int:
        return len(self._specs)

    @property
    def names(self) -> list[str]:
        return list(self._specs)

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def filter(self, include: list[str] | None = None, exclude: list[str] | None = None) -> "ToolSet":
        def matched(name: str, patterns: list[str]) -> bool:
            return any(fnmatch(name, p) for p in patterns)

        specs = [
            s for s in self._specs.values()
            if (include is None or matched(s.name, include))
            and not (exclude and matched(s.name, exclude))
        ]
        return ToolSet(specs)

    def to_llm_tools(self) -> list[dict[str, Any]]:
        """OpenAI function 格式，直接喂给 llm.bind_tools()。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": s.name,
                    "description": s.description,
                    "parameters": s.parameters or dict(EMPTY_SCHEMA),
                },
            }
            for s in self._specs.values()
        ]


async def build_toolset(
    sources: list[ToolSource] | ToolSource,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
) -> ToolSet:
    if not isinstance(sources, list):
        sources = [sources]
    specs: list[ToolSpec] = []
    for src in sources:
        specs.extend(await src.list_tools())
    return ToolSet(specs).filter(include=include, exclude=exclude)
