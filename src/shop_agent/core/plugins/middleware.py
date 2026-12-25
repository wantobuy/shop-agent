"""横切中间件：挂在工具调用固定切点上，与业务无关。"""
from __future__ import annotations

import logging
import time
from fnmatch import fnmatch

from ..context import ExecutionContext
from ..tools.pipeline import ToolCall, ToolResult

logger = logging.getLogger("shop_agent.middleware")

_LIMIT_KEY = "_mw_rate_limit"


class Middleware:
    async def before_tool(self, ctx: ExecutionContext, call: ToolCall) -> ToolResult | None:
        return None

    async def after_tool(self, ctx: ExecutionContext, call: ToolCall, result: ToolResult) -> None:
        return None

    async def on_error(self, ctx: ExecutionContext, call: ToolCall, exc: Exception) -> ToolResult | None:
        return None


class RateLimit(Middleware):
    """单轮内某类工具的调用次数上限（按 glob 匹配）。"""

    def __init__(self, max_calls: int, watch: tuple[str, ...] = (), message: str = "") -> None:
        self.max_calls = max_calls
        self.watch = watch
        self.message = message

    def _watched(self, name: str) -> bool:
        return not self.watch or any(fnmatch(name, p) for p in self.watch)

    async def before_tool(self, ctx: ExecutionContext, call: ToolCall) -> ToolResult | None:
        if not self._watched(call.name):
            return None
        counts = ctx.scratch.setdefault(_LIMIT_KEY, {})
        if counts.get(call.name, 0) >= self.max_calls:
            return ToolResult(
                ok=False,
                error=self.message or f"本轮 {call.name} 已调用 {self.max_calls} 次，请用已有结果作答",
                code="guardrail",
            )
        counts[call.name] = counts.get(call.name, 0) + 1
        return None


class Audit(Middleware):
    """把每次工具调用写进 trace，便于回放与对账。"""

    async def after_tool(self, ctx: ExecutionContext, call: ToolCall, result: ToolResult) -> None:
        payload = {
            "phase": "tool",
            "name": call.name,
            "ok": result.ok,
            "latency_ms": result.latency_ms,
            "error": result.error,
            "ts": time.time(),
        }
        try:
            await ctx.trace.record(ctx.session_id, ctx.run_id, payload)
        except Exception as exc:  # trace 失败不能影响主流程
            logger.warning("[audit] trace 写入失败: %s", exc)


class Retry(Middleware):
    """工具失败后按次数重试（幂等工具才建议开启）。"""

    def __init__(self, times: int = 2, watch: tuple[str, ...] = ()) -> None:
        self.times = times
        self.watch = watch

    async def on_error(self, ctx: ExecutionContext, call: ToolCall, exc: Exception) -> ToolResult | None:
        if self.watch and not any(fnmatch(call.name, p) for p in self.watch):
            return None
        attempts = ctx.scratch.setdefault("_mw_retry", {})
        used = attempts.get(call.name, 0)
        if used >= self.times:
            return None
        attempts[call.name] = used + 1
        return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}（已重试 {used + 1} 次）")


class Forbid(Middleware):
    """硬拦截：某些工具不允许模型直接调用（如 pay），必须走确认流。"""

    def __init__(self, patterns: tuple[str, ...], message: str = "") -> None:
        self.patterns = patterns
        self.message = message

    async def before_tool(self, ctx: ExecutionContext, call: ToolCall) -> ToolResult | None:
        if any(fnmatch(call.name, p) for p in self.patterns):
            return ToolResult(
                ok=False,
                error=self.message or f"{call.name} 不允许由模型直接执行，请走确认流程",
                code="guardrail",
            )
        return None


class InjectArgs(Middleware):
    """参数注入：把上下文里的身份补齐到工具参数（如 agent_user_ref / agent_code）。

    mapping 形如 {"agent_user_ref": "user_ref", "agent_code": "tenant"}，
    右侧是 ExecutionContext 的属性名；取不到时再查 ctx.headers。
    """

    def __init__(self, mapping: dict[str, str], overwrite: bool = False) -> None:
        self.mapping = mapping
        self.overwrite = overwrite

    async def before_tool(self, ctx: ExecutionContext, call: ToolCall) -> ToolResult | None:
        spec = getattr(call, "spec", None)
        schema = getattr(spec, "parameters", None) if spec is not None else None
        properties = schema.get("properties") if isinstance(schema, dict) else None

        for arg_name, attr in self.mapping.items():
            if not self.overwrite and call.args.get(arg_name):
                continue
            # 工具有明确参数表时只注入它声明的参数；guide_search 这类没有
            # agent_user_ref 的工具不能被强行塞参数，否则 MCP 直接校验失败。
            if isinstance(properties, dict):
                if properties and arg_name not in properties:
                    continue
            elif isinstance(schema, dict) and schema.get("additionalProperties") is False:
                continue
            value = getattr(ctx, attr, None) or ctx.headers.get(attr)
            if value is not None:
                call.args[arg_name] = value
        return None
