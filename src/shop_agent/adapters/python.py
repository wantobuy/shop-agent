"""本地函数即工具：一个装饰器接入，适合轻量场景和测试。"""
from __future__ import annotations

from inspect import Parameter, signature
from typing import Any, Callable

from ..core.tools.registry import ToolSpec

_TYPE_MAP = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    dict: "object",
    list: "array",
}


def schema_from_signature(fn: Callable) -> dict[str, Any]:
    params = [p for p in signature(fn).parameters.values() if p.name != "ctx"]
    # 约定：单参数 args / kwargs 且无注解时，视为接收完整参数对象
    if len(params) == 1 and params[0].name in ("args", "kwargs") and params[0].annotation is Parameter.empty:
        return {"type": "object", "properties": {}}

    properties: dict[str, Any] = {}
    required: list[str] = []
    for param in params:
        annotation = param.annotation if param.annotation is not Parameter.empty else str
        properties[param.name] = {"type": _TYPE_MAP.get(annotation, "string")}
        if param.default is Parameter.empty:
            required.append(param.name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def tool(
    name: str | None = None,
    description: str | None = None,
    parameters: dict[str, Any] | None = None,
):
    """@tool() 装饰器：把函数变成 ToolSpec。

    函数签名可以是 (args_dict) 或 (args_dict, ctx)。
    """

    def decorator(fn: Callable) -> ToolSpec:
        return ToolSpec(
            name=name or fn.__name__,
            description=description or (fn.__doc__ or "").strip(),
            parameters=parameters or schema_from_signature(fn),
            fn=fn,
        )

    return decorator


class FunctionToolSource:
    def __init__(self, *specs: ToolSpec) -> None:
        self.specs = list(specs)

    async def list_tools(self) -> list[ToolSpec]:
        return list(self.specs)
