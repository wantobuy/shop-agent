"""有界 ReAct 循环：流式文本 + 并行工具调用 + 事件输出。

刻意保持小：不做 plan、不做业务判断，只负责"模型说 → 调工具 → 再说"。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ..context import ExecutionContext
from ..protocol import AgentEvent, Done, ErrorEvent, TextDelta, Thinking, ToolEnd, ToolStart
from ..store.base import Message
from ..tools.pipeline import ToolCall, ToolPipeline
from .base import RunState, message_reasoning, message_text

logger = logging.getLogger("shop_agent.loop")

# 落库的工具结果摘要长度：够模型复用数据，又不至于把历史撑爆
TRACE_LIMIT = 1500


class LoopRunner:
    name = "react"

    def __init__(
        self,
        llm: Any,
        pipeline: ToolPipeline,
        system_prompt: str = "",
        max_turns: int = 8,
        prepare: Any = None,
        gate: Any = None,
        persist_trace: Any = None,
    ) -> None:
        self.llm = llm
        self.pipeline = pipeline
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        # 业务钩子：async (ctx, state) -> (messages, toolset) | None
        # 用于替换/改写本轮 messages 与可用工具（技能收窄、deterministic 任务等）
        self.prepare = prepare
        self.gate = gate
        # 业务钩子：async (ctx, messages) -> None
        # 每轮工具执行完立即落库；进程中途崩溃时已完成的工具结果不会丢
        self.persist_trace = persist_trace

    def _bind(self, toolset: Any = None) -> Any:
        toolset = toolset if toolset is not None else self.pipeline.toolset
        llm_tools = toolset.to_llm_tools()
        if not llm_tools:
            return self.llm
        try:
            return self.llm.bind_tools(llm_tools)
        except NotImplementedError:  # 自定义 ChatModel 可能不支持 schema 绑定
            return self.llm

    async def _chunks(self, llm: Any, messages: list[Any]) -> AsyncIterator[Any]:
        """模型流式输出；配了闸门就走闸门，避免重复两段 for。"""
        if self.gate is None:
            async for chunk in llm.astream(messages):
                yield chunk
            return
        async with self.gate.llm():
            async for chunk in llm.astream(messages):
                yield chunk

    async def run(self, ctx: ExecutionContext, state: RunState) -> AsyncIterator[AgentEvent]:
        # PlanRunner 可按步骤收窄工具；普通 ReAct 继续用全量工具
        toolset = state.extra.get("toolset") or self.pipeline.toolset
        if self.prepare is not None:
            prepared = await self.prepare(ctx, state)
            if prepared is not None:
                messages, toolset = prepared
                state.messages = messages
        llm = self._bind(toolset)
        reason = "max_turns"
        produced_text = False
        try:
            for _turn in range(self.max_turns):
                aggregated: Any = None
                started = time.monotonic()
                first_ms: int | None = None
                chars = 0
                logger.info("[llm] turn=%d 请求 msgs=%d", _turn + 1, len(state.messages))
                async for chunk in self._chunks(llm, state.messages):
                    if first_ms is None:
                        first_ms = int((time.monotonic() - started) * 1000)
                    aggregated = chunk if aggregated is None else aggregated + chunk
                    _add_usage(state, chunk)
                    # 思考阶段没有正文，透出 thinking 事件，前端才不会显示成卡死
                    reasoning = message_reasoning(chunk)
                    if reasoning:
                        yield Thinking(text=reasoning)
                    text = message_text(chunk)
                    if text:
                        chars += len(text)
                        produced_text = True
                        yield TextDelta(text=text)
                logger.info(
                    "[llm] turn=%d 完成 首包=%sms 总计=%dms 输出=%d字",
                    _turn + 1, first_ms, int((time.monotonic() - started) * 1000), chars,
                )

                if aggregated is None:
                    break

                ai = AIMessage(content=message_text(aggregated), tool_calls=aggregated.tool_calls or [])
                state.messages.append(ai)

                calls = ai.tool_calls or []
                if not calls:
                    reason = "stop"
                    break

                # 工具痕迹随消息一起落库：下一轮模型能复用上一轮查到的数据
                batch: list[Message] = [
                    Message(role="assistant", content=ai.content or "", tool_calls=calls)
                ]

                for call in calls:
                    yield ToolStart(id=call.get("id", ""), name=call.get("name", ""), args=call.get("args") or {})

                results = await asyncio.gather(
                    *[
                        self.pipeline.invoke(
                            ctx,
                            ToolCall(name=c.get("name", ""), args=c.get("args") or {}, id=c.get("id", "")),
                            toolset=toolset,
                        )
                        for c in calls
                    ]
                )

                # 先把本轮痕迹组装并落库，再发 ToolEnd：
                # 客户端看到 ToolEnd 就断开时，这些结果已经可复用
                for call, result in zip(calls, results):
                    batch.append(
                        Message(
                            role="tool",
                            content=result.preview(limit=TRACE_LIMIT)
                            if result.ok
                            else f"ERROR: {result.error}",
                            tool_call_id=call.get("id", ""),
                        )
                    )
                state.extra.setdefault("trace", []).extend(batch)
                await self._persist_trace(ctx, batch)

                for call, result in zip(calls, results):
                    yield ToolEnd(
                        id=call.get("id", ""),
                        name=call.get("name", ""),
                        ok=result.ok,
                        preview=result.preview(),
                        error=result.error,
                    )
                    # 供 Pack 的 after_run 渲染卡片，避免再查一次数据
                    state.extra.setdefault("tool_results", []).append(
                        {"name": call.get("name", ""), "ok": result.ok, "data": result.data}
                    )
                    state.messages.append(
                        ToolMessage(
                            content=result.preview(limit=4000)
                            if result.ok
                            else f"ERROR: {result.error}",
                            tool_call_id=call.get("id", ""),
                            name=call.get("name", ""),
                        )
                    )
        except Exception as exc:  # 不把异常抛给宿主，交给前端展示
            yield ErrorEvent(code=type(exc).__name__, message=str(exc))
            yield Done(reason="error", usage=state.extra.get("usage") or {})
            return

        # 工具轮次用尽但没产出任何文字：补一次“无工具总结”，否则 PlanRunner
        # 会把整个步骤判失败，用户只看到工具卡、没有回答。
        if reason == "max_turns" and not produced_text:
            try:
                logger.info("[llm] 工具轮次用尽，补一次无工具总结 msgs=%d", len(state.messages))
                nudge = HumanMessage(
                    content="（系统提示）工具调用轮次已用尽。请直接基于以上已获得的工具结果回答用户，不要再调用工具。"
                )
                synthesized: Any = None
                chars = 0
                async for chunk in self._chunks(self.llm, [*state.messages, nudge]):
                    _add_usage(state, chunk)
                    synthesized = chunk if synthesized is None else synthesized + chunk
                    text = message_text(chunk)
                    if text:
                        chars += len(text)
                        yield TextDelta(text=text)
                if synthesized is not None and message_text(synthesized):
                    state.messages.append(AIMessage(content=message_text(synthesized)))
                    reason = "stop"
                    logger.info("[llm] 总结完成 输出=%d字", chars)
                else:
                    logger.warning("[llm] 总结为空，保留 max_turns")
            except Exception as exc:  # 总结失败不回滚已产出的工具结果
                logger.warning("[llm] 总结失败 err=%s", exc)

        yield Done(reason=reason, usage=state.extra.get("usage") or {})

    async def _persist_trace(self, ctx: ExecutionContext, batch: list[Message]) -> None:
        """工具痕迹即时落库；失败只告警，不能影响对话本身。"""
        if self.persist_trace is None or not batch:
            return
        try:
            await self.persist_trace(ctx, batch)
        except Exception as exc:
            logger.warning("[trace] 工具痕迹落库失败 sid=%s err=%s", ctx.session_id, exc)


def _add_usage(state: RunState, chunk: Any) -> None:
    """累计 token 用量（不同模型有的给 usage_metadata，有的塞 response_metadata）。"""
    meta = getattr(chunk, "usage_metadata", None) or {}
    if not meta:
        raw = (getattr(chunk, "response_metadata", None) or {}).get("token_usage") or {}
        meta = {
            "input_tokens": raw.get("prompt_tokens"),
            "output_tokens": raw.get("completion_tokens"),
            "total_tokens": raw.get("total_tokens"),
        }
    if not meta:
        return
    usage = state.extra.setdefault("usage", {})
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = meta.get(key)
        if isinstance(value, int) and value > 0:
            usage[key] = usage.get(key, 0) + value
