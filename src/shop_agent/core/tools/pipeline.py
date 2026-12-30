"""工具调用管线：策略 → 中间件 → 执行 → 中间件 → 账本。

顺序是框架不变量（审计可对账），中间件只能挂在这些固定切点上。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from ..context import ExecutionContext
from ..ports import LedgerPort, NullLedger
from .policy import ToolPolicy
from .registry import ToolSet

logger = logging.getLogger("shop_agent.tools")

_ARGS_LOG_LIMIT = 300


def _args_brief(args: dict[str, Any]) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(args)
    return text if len(text) <= _ARGS_LOG_LIMIT else f"{text[:_ARGS_LOG_LIMIT]}…"


def _result_brief(result: "ToolResult") -> str:
    """结果规模摘要：搜索类工具最关键的信息是「几条」，而不是整段 JSON。"""
    if not result.ok:
        return ""
    data = result.data
    if isinstance(data, list):
        return f"结果={len(data)}条"
    if isinstance(data, dict):
        for key in ("products", "items", "list", "rows", "orders", "batches", "data"):
            val = data.get(key)
            if isinstance(val, list):
                return f"结果={len(val)}条({key})"
        return f"keys={','.join(list(data)[:6])}" if data else ""
    return ""


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    # 由 ToolPipeline 在执行前补齐，中间件可据此判断参数 schema
    spec: Any = None


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    error: str | None = None
    latency_ms: int = 0
    # 失败归类：guardrail = 策略/限流/禁止 拦截（预期行为，不是故障）
    code: str | None = None

    def preview(self, limit: int = 200) -> str:
        """文本预览：结构化结果转 JSON（不能用 str()，那是 Python repr，模型和前端都读不了）。

        超长时截断并显式标记，避免看起来像"半截 JSON"。
        """
        data = self.data if self.ok else self.error
        if data is None:
            text = ""
        elif isinstance(data, (dict, list)):
            text = json.dumps(data, ensure_ascii=False, default=str)
        else:
            text = str(data)
        if limit and len(text) > limit:
            return f"{text[:limit]}…(共 {len(text)} 字)"
        return text


class ToolPipeline:
    def __init__(
        self,
        toolset: ToolSet,
        policy: ToolPolicy | None = None,
        middleware: list[Any] | None = None,
        ledger: LedgerPort | None = None,
        timeout_s: float = 60.0,
        gate: Any = None,
    ) -> None:
        self.toolset = toolset
        self.policy = policy
        self.middleware = list(middleware or [])
        self.ledger = ledger or NullLedger()
        self.timeout_s = timeout_s
        self.gate = gate

    async def invoke(self, ctx: ExecutionContext, call: ToolCall, toolset: ToolSet | None = None) -> ToolResult:
        """toolset 可选：业务钩子按轮收窄工具时传入，缺省用管线自己的。"""
        active_toolset = toolset if toolset is not None else self.toolset
        started = time.monotonic()

        result = await self._decide(ctx, call, active_toolset)

        result.latency_ms = int((time.monotonic() - started) * 1000)
        for mw in reversed(self.middleware):
            await mw.after_tool(ctx, call, result)

        await self.ledger.record_tool_call(
            ctx.run_id, ctx.session_id, call.name, call.args,
            result.ok, result.latency_ms, result.error,
            # 工具入参里的幂等键自动进账本，下单/支付重复提交可回查
            idempotency_key=(call.args or {}).get("idempotency_key"),
        )
        # 统一收口日志：主线一行 INFO（谁/成败/耗时），入参只进 DEBUG（含用户隐私）；
        # 策略拦截属于预期护栏，记 INFO 而不是 WARNING，避免把正常行为当日志噪音。
        brief = _result_brief(result)
        logger.info(
            "[tool] %s ok=%s %dms%s",
            call.name, result.ok, result.latency_ms, f" {brief}" if brief else "",
        )
        logger.debug("[tool] %s args=%s", call.name, _args_brief(call.args))
        if not result.ok:
            if result.code == "guardrail":
                logger.info("[tool] %s 已拦截: %s", call.name, result.error)
            else:
                logger.warning("[tool] %s 失败: %s", call.name, result.error)
        return result

    async def _decide(self, ctx: ExecutionContext, call: ToolCall, active_toolset: ToolSet) -> ToolResult:
        """策略 → 中间件 → 执行。只负责产出结果，计时/记账/日志统一在外面做。"""
        reused = await self._reuse(ctx, call)
        if reused is not None:
            return reused

        # 先解析 spec：中间件（如 InjectArgs）需要知道工具参数 schema，
        # 避免把 agent_user_ref 注入到 guide_search 这类不接受该参数的工具。
        spec = active_toolset.get(call.name)
        call.spec = spec

        if self.policy:
            reason = self.policy.reject_reason(ctx, call.name, call.args)
            if reason:
                return ToolResult(ok=False, error=reason, code="guardrail")

        for mw in self.middleware:
            shortcut = await mw.before_tool(ctx, call)
            if shortcut is not None:
                return shortcut

        if spec is None:
            # 技能收窄后模型可能仍按旧印象调用别的工具，把本轮可用的列出来便于它自我纠正
            available = ", ".join(sorted(active_toolset.names)) or "无"
            return ToolResult(ok=False, error=f"未知工具: {call.name}（本轮可用工具：{available}）")

        if self.policy:
            self.policy.note(ctx, call.name, call.args)
        try:
            if self.gate is not None:
                async with self.gate.tool(call.name):
                    data = await asyncio.wait_for(spec.invoke(call.args, ctx), timeout=self.timeout_s)
            else:
                data = await asyncio.wait_for(spec.invoke(call.args, ctx), timeout=self.timeout_s)
            # MCP 业务拒绝常以 200 + {"error":...} 返回；不能当成功喂给模型，
            # 否则模型会以为查到了数据，反复重试同一个工具。
            if isinstance(data, dict) and data.get("error"):
                return ToolResult(
                    ok=False,
                    data=data,
                    error=str(data.get("message") or data["error"]),
                    code="tool_error",
                )
            # 工具声明了 context_extract 时，把返回值里的关键实体（如商品列表）
            # 沉淀进本轮上下文；后续模型轮次的 system prompt 能直接读到，
            # 不用再从历史工具结果里猜 sku_id。
            extract = getattr(spec, "context_extract", None)
            if extract is not None:
                try:
                    derived = extract(data)
                except Exception:  # 提取器失败不影响主流程
                    derived = None
                if isinstance(derived, dict) and derived:
                    ctx.scratch.setdefault("context", {}).update(derived)
            return ToolResult(ok=True, data=data)
        except asyncio.TimeoutError:
            return ToolResult(ok=False, error=f"工具 {call.name} 超时（{self.timeout_s}s）")
        except Exception as exc:  # 工具异常不打断循环，交给模型决定下一步
            for mw in reversed(self.middleware):
                handled = await mw.on_error(ctx, call, exc)
                if handled is not None:
                    return handled
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")

    async def _reuse(self, ctx: ExecutionContext, call: ToolCall) -> ToolResult | None:
        """幂等键命中已成功记录时直接复用结果，不再重复执行。

        覆盖两种场景：崩溃/断连后用户重发同一请求，以及前端双击导致的重复提交。
        只有工具入参显式带 idempotency_key 才走这条路，避免误判正常重复调用。
        """
        key = str((call.args or {}).get("idempotency_key") or "").strip()
        if not key:
            return None
        finder = getattr(self.ledger, "find_tool_call", None)
        if finder is None:
            return None
        try:
            hit = await finder(ctx.session_id, key)
        except Exception as exc:  # 回查失败按未命中处理，不影响本次执行
            logger.warning("[tool] 幂等回查失败 key=%s err=%s", key, exc)
            return None
        if not hit or not hit.get("ok"):
            return None
        logger.info("[tool] %s 幂等复用 key=%s 本次不重复执行", call.name, key)
        return ToolResult(
            ok=True,
            data={
                "reused": True,
                "tool": hit.get("name") or call.name,
                "idempotency_key": key,
                "status": hit.get("status") or "succeeded",
                "note": "该请求此前已成功提交，本次未重复执行；如需再来一次请换一个幂等键",
            },
        )
