"""计划-执行范式（完整版）：规划 → 逐步执行 → 审批断点 → 失败重规划 → 续跑。

与极简版的区别：
- 计划是一等公民：步骤落库（step_key 幂等），失败可重规划；
- 高风险工具（pay/checkout/refund）执行前暂停，产出 Approval 事件等人工确认；
- resume 从已存计划继续，跳过已完成步骤。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator

from langchain_core.messages import HumanMessage, SystemMessage

from ..context import ExecutionContext
from ..protocol import (
    AgentEvent,
    Approval,
    Block,
    BlockEvent,
    Done,
    ErrorEvent,
    Plan,
    Task,
    TextDelta,
)
from ..tools.pipeline import ToolPipeline
from .base import RunState
from .loop import LoopRunner

logger = logging.getLogger("shop_agent.plan")

_PLAN_SYSTEM = (
    "你是任务规划器。根据用户请求与可用能力，输出 2-6 个执行步骤。"
    "不要回答用户问题，不要输出 Markdown。"
    '只输出 JSON：{"steps":[{"title":"步骤描述","tool":"可选工具名"}]}，不要解释。'
    "只有用户明确要求“加入购物车/加购/下单/支付/退款”时，才允许规划 "
    "cart_add、checkout、pay、refund 等写操作；"
    "如果用户只是要购买清单、准备清单或商品推荐，只规划查询和汇总，禁止规划 cart_add。"
)


def _extract_json(text: str) -> dict[str, Any]:
    """从模型输出里找第一个可解析的 JSON 对象（允许前后有解释文字）。"""
    decoder = json.JSONDecoder()
    for idx, char in enumerate(text or ""):
        if char != "{":
            continue
        try:
            data, _ = decoder.raw_decode(text[idx:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return {}


@dataclass
class PlanStep:
    key: str
    title: str
    tool: str | None = None
    status: str = "pending"  # pending | running | done | failed | skipped
    output: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "title": self.title, "tool": self.tool, "status": self.status}


@dataclass
class PlanBudget:
    max_steps: int = 8
    max_replans: int = 2
    replans: int = 0
    steps_done: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_steps": self.max_steps,
            "max_replans": self.max_replans,
            "replans": self.replans,
            "steps_done": self.steps_done,
        }


def parse_steps(text: str) -> list[PlanStep]:
    data = _extract_json(text or "")
    raw: list[Any] = data.get("steps") or []
    if not isinstance(raw, list):
        raw = []
    steps: list[PlanStep] = []
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            steps.append(PlanStep(key=f"s{idx}", title=item.strip()))
        elif isinstance(item, dict) and item.get("title"):
            steps.append(PlanStep(key=f"s{idx}", title=str(item["title"]), tool=item.get("tool")))
    return steps


class PlanRunner:
    name = "plan_execute"

    def __init__(
        self,
        llm: Any,
        pipeline: ToolPipeline,
        prepare: Any = None,
        store: Any = None,
        gate: Any = None,
        approve_tools: tuple[str, ...] = ("pay", "checkout", "refund"),
        max_steps: int = 8,
        max_replans: int = 2,
        step_max_turns: int = 4,
        plan_timeout: float = 30.0,
        plan_llm: Any = None,
        persist_trace: Any = None,
    ) -> None:
        self.llm = llm
        # 规划可以用更便宜/关掉 thinking 的模型；步骤执行仍用主模型
        self.plan_llm = plan_llm or llm
        self.pipeline = pipeline
        self.prepare = prepare
        self.store = store
        self.gate = gate
        self.approve_tools = approve_tools
        self.max_steps = max_steps
        self.max_replans = max_replans
        self.step_max_turns = step_max_turns
        # 规划是阻塞式调用：不设上限时模型可能长篇回答，用户要等 1-2 分钟
        self.plan_timeout = float(plan_timeout)
        self.persist_trace = persist_trace

    # ---------- 对外入口 ----------
    async def run(self, ctx: ExecutionContext, state: RunState) -> AsyncIterator[AgentEvent]:
        try:
            steps = await self._plan(ctx, state)
        except Exception as exc:
            yield ErrorEvent(code="plan_failed", message=str(exc))
            yield Done(reason="error")
            return

        if not steps:
            # 规划失败：退回单步执行，至少把用户请求处理掉
            logger.warning("[plan] 规划结果为空，退回单步执行")
            steps = [PlanStep(key="s0", title=state.user_text or "处理用户请求")]

        budget = PlanBudget(max_steps=self.max_steps, max_replans=self.max_replans)
        steps = steps[: budget.max_steps]
        # 规划结果打一行：排查"为什么只做了 2 步 / 为什么没走工具"时最有用
        logger.info(
            "[plan] run=%s 生成 %d 步: %s",
            ctx.run_id, len(steps),
            " | ".join(f"{i + 1}.{s.title}" + (f"[{s.tool}]" if s.tool else "") for i, s in enumerate(steps)),
        )
        await self._save_task(ctx, "running", steps, budget)
        yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="created")

        async for event in self._execute(ctx, state, steps, budget):
            yield event

    async def resume(self, ctx: ExecutionContext, run_id: str) -> AsyncIterator[AgentEvent]:
        """从已存计划继续：已完成步骤跳过，暂停点若已批准则继续。"""
        if self.store is None or not hasattr(self.store, "load_task"):
            yield ErrorEvent(code="resume_unavailable", message="当前存储不支持任务续跑")
            yield Done(reason="error")
            return

        task = await self.store.load_task(run_id)
        if not task:
            yield ErrorEvent(code="run_not_found", message=f"找不到运行记录 {run_id}")
            yield Done(reason="error")
            return

        plan = task.get("plan") or {}
        steps = [
            PlanStep(
                key=s.get("step_key") or f"s{s.get('idx', 0)}",
                title=s.get("title") or "",
                status=s.get("status") or "pending",
                output=(s.get("output") or {}).get("text", "") if isinstance(s.get("output"), dict) else "",
            )
            for s in task.get("steps") or []
        ]
        budget_raw = task.get("budget") or {}
        budget = PlanBudget(
            max_steps=budget_raw.get("max_steps", self.max_steps),
            max_replans=budget_raw.get("max_replans", self.max_replans),
            replans=budget_raw.get("replans", 0),
            steps_done=budget_raw.get("steps_done", 0),
        )
        state = RunState(messages=[], user_text=plan.get("user_text", ""), extra={"resumed": True})
        yield Plan(run_id=run_id, steps=[s.to_dict() for s in steps], status="running")
        async for event in self._execute(ctx, state, steps, budget):
            yield event

    # ---------- 规划 ----------
    def _messages_with_history(self, prompt: str, state: RunState) -> list[Any]:
        """把本轮指令合并进已有系统提示，并保留历史消息。

        ShopAgent 传入的 state.messages 已含历史与当前用户消息；PlanRunner 之前
        只拿 user_text，导致「上面的清单」这类指代在规划和执行时全部丢失。
        """
        messages = list(state.messages or [])
        if messages and isinstance(messages[0], SystemMessage):
            messages[0] = SystemMessage(content=f"{prompt}\n\n{messages[0].content}")
        else:
            messages.insert(0, SystemMessage(content=prompt))
        if len(messages) == 1:  # resume / 无历史时至少给一条用户消息
            messages.append(HumanMessage(content=state.user_text or "继续"))
        return messages

    def _plan_messages(self, prompt: str, state: RunState) -> list[Any]:
        """规划带规划指令、技能摘要和对话历史，不带运行时技能正文。

        技能正文里可能有「必须输出 Markdown 表格」这类回答格式要求，
        带进规划会让模型直接回答用户问题，规划结果就不是 JSON。
        """
        history = [m for m in (state.messages or []) if not isinstance(m, SystemMessage)]
        brief = str(state.extra.get("skill_brief") or "").strip()
        content = f"{prompt}\n\n{brief}" if brief else prompt
        messages: list[Any] = [SystemMessage(content=content), *history]
        if not history:
            messages.append(HumanMessage(content=state.user_text or "继续"))
        return messages

    async def _plan(self, ctx: ExecutionContext, state: RunState) -> list[PlanStep]:
        tools_hint = "、".join(self.pipeline.toolset.names[:20]) or "（无可用工具）"
        prompt = f"{_PLAN_SYSTEM}\n可用工具：{tools_hint}"
        messages = self._plan_messages(prompt, state)
        started = time.monotonic()
        logger.info(
            "[plan] run=%s 规划请求 工具=%d 消息=%d",
            ctx.run_id, len(self.pipeline.toolset), len(messages),
        )
        try:
            if self.gate is None:
                response = await asyncio.wait_for(
                    self.plan_llm.ainvoke(messages), timeout=self.plan_timeout
                )
            else:
                async with self.gate.llm():
                    response = await asyncio.wait_for(
                        self.plan_llm.ainvoke(messages), timeout=self.plan_timeout
                    )
        except asyncio.TimeoutError:
            logger.warning(
                "[plan] run=%s 规划超时 %.0fs，退回单步执行",
                ctx.run_id, self.plan_timeout,
            )
            return []

        raw = response.content if isinstance(response.content, str) else str(response.content)
        steps = parse_steps(raw)
        logger.info(
            "[plan] run=%s 规划完成 耗时=%dms 输出=%d字 步骤=%d",
            ctx.run_id, int((time.monotonic() - started) * 1000), len(raw), len(steps),
        )
        if not steps:
            logger.warning(
                "[plan] run=%s 规划未解析出步骤 raw=%s",
                ctx.run_id, raw[:300].replace("\n", " "),
            )
        return steps

    # ---------- 执行 ----------
    async def _execute(
        self,
        ctx: ExecutionContext,
        state: RunState,
        steps: list[PlanStep],
        budget: PlanBudget,
    ) -> AsyncIterator[AgentEvent]:
        inner = LoopRunner(
            self.llm,
            self.pipeline,
            max_turns=self.step_max_turns,
            prepare=self.prepare,
            gate=self.gate,
            persist_trace=self.persist_trace,
        )
        # 各步骤共享工具结果：否则 after_run 拿不到 plan 里查到的商品，前端没有商品卡
        shared_results = state.extra.setdefault("tool_results", [])
        shared_usage = state.extra.setdefault("usage", {})
        plan_text = "\n".join(f"{i + 1}. {s.title}" for i, s in enumerate(steps))

        for idx, step in enumerate(steps):
            if step.status in ("done", "skipped"):
                continue

            if await self._cancel_requested(ctx):
                yield Task(run_id=ctx.run_id, status="cancelled")
                yield Done(reason="cancelled")
                return

            if step.tool and self._needs_approval(step.tool):
                async for event in self._pause_for_approval(ctx, step, steps):
                    yield event
                return

            step.status = "running"
            # 每个步骤一份新的工具调用预算；dedupe 仍跨步骤生效
            reset_counts = getattr(self.pipeline.policy, "reset_counts", None)
            if reset_counts is not None:
                reset_counts(ctx)
            await self._upsert_step(ctx, idx, step, status="running")
            logger.info(
                "[plan] run=%s 步骤 %d/%d 开始: %s%s",
                ctx.run_id, idx + 1, len(steps), step.title,
                f"（工具={step.tool}）" if step.tool else "",
            )
            yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="running")

            done_summary = "\n".join(
                f"- {s.title}：{s.output[:120]}" for s in steps if s.status == "done" and s.output
            )
            tool_hint = f"本步建议工具：{step.tool}\n" if step.tool else ""
            step_prompt = (
                f"整体计划：\n{plan_text}\n\n"
                f"当前步骤（{idx + 1}/{len(steps)}）：{step.title}\n"
                f"{tool_hint}"
                f"已完成步骤结果：\n{done_summary or '（无）'}\n\n"
                "只完成当前步骤，完成后简要说明结果。"
            )
            step_extra: dict[str, Any] = {
                "tool_results": shared_results,
                "usage": shared_usage,
            }
            if step.tool:
                step_toolset = self.pipeline.toolset.filter(include=[step.tool])
                if len(step_toolset):
                    # 计划里写了工具就收窄到该工具，避免“步骤说 product_search、实际调 guide_search”
                    step_extra["toolset"] = step_toolset
                else:
                    logger.warning("[plan] 步骤工具不存在，沿用全量工具: %s", step.tool)
            step_state = RunState(
                messages=self._messages_with_history(step_prompt, state),
                user_text=state.user_text,
                extra=step_extra,
            )

            text_parts: list[str] = []
            failed = False
            async for event in inner.run(ctx, step_state):
                if isinstance(event, TextDelta):
                    text_parts.append(event.text)
                    yield event
                elif isinstance(event, ErrorEvent):
                    failed = True
                    yield event
                elif isinstance(event, BlockEvent):
                    yield event
                elif isinstance(event, Done):
                    if event.reason == "error":
                        failed = True
                    elif event.reason == "max_turns" and not text_parts:
                        # 只调工具、没产出任何文字：这一步实际没完成
                        failed = True

            step.output = "".join(text_parts)
            step.status = "failed" if failed else "done"
            logger.info(
                "[plan] run=%s 步骤 %d/%d 结束: %s 输出=%d 字",
                ctx.run_id, idx + 1, len(steps), step.status, len(step.output),
            )
            budget.steps_done += 1
            await self._upsert_step(ctx, idx, step, status=step.status)

            yield Task(
                run_id=ctx.run_id,
                status=step.status,
                progress=(idx + 1) / max(1, len(steps)),
                detail={"step": step.title},
            )

            if failed:
                async for event in self._maybe_replan(ctx, state, steps, idx, budget):
                    yield event
                return

        await self._save_task(ctx, "done", steps, budget)
        yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="done")
        yield Done(reason="stop")

    async def _maybe_replan(
        self,
        ctx: ExecutionContext,
        state: RunState,
        steps: list[PlanStep],
        failed_idx: int,
        budget: PlanBudget,
    ) -> AsyncIterator[AgentEvent]:
        if budget.replans >= budget.max_replans:
            await self._save_task(ctx, "failed", steps, budget)
            yield Task(run_id=ctx.run_id, status="failed", detail={"step": steps[failed_idx].title})
            yield Done(reason="error")
            return

        budget.replans += 1
        # 重规划时清掉 dedupe，否则重试的步骤连相同查询都发不出去
        reset_counts = getattr(self.pipeline.policy, "reset_counts", None)
        if reset_counts is not None:
            reset_counts(ctx, clear_seen=True)
        remaining = [s for s in steps if s.status not in ("done", "skipped")]
        yield Task(
            run_id=ctx.run_id,
            status="replanning",
            detail={"replans": budget.replans, "failed_step": steps[failed_idx].title},
        )
        async for event in self._execute(ctx, state, remaining, budget):
            yield event

    # ---------- 审批 ----------
    def _needs_approval(self, tool: str) -> bool:
        return any(tool == t or tool.startswith(f"{t}_") for t in self.approve_tools)

    async def _pause_for_approval(
        self, ctx: ExecutionContext, step: PlanStep, steps: list[PlanStep]
    ) -> AsyncIterator[AgentEvent]:
        approval_id = f"{ctx.run_id}:{step.key}"
        payload = {"step_key": step.key, "tool": step.tool, "title": step.title}
        if self.store is not None and hasattr(self.store, "save_approval"):
            await self.store.save_approval(
                approval_id, ctx.run_id, kind="tool", title=f"确认执行：{step.title}", payload=payload
            )
        await self._save_task(ctx, "paused", steps, PlanBudget())

        yield Approval(
            approval_id=approval_id,
            kind="tool",
            title=f"确认执行：{step.title}",
            payload=payload,
        )
        yield BlockEvent(
            block=Block(kind="card", card_type="approval", data={"approval_id": approval_id, **payload})
        )
        yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="paused")
        yield Done(reason="paused")

    # ---------- 存储 / 取消 ----------
    async def _save_task(self, ctx: ExecutionContext, status: str, steps: list[PlanStep], budget: PlanBudget) -> None:
        if self.store is None or not hasattr(self.store, "save_task"):
            return
        plan = {
            "user_text": self._user_text_of(ctx),
            "steps": [s.to_dict() for s in steps],
        }
        await self.store.save_task(ctx.run_id, ctx.session_id, status=status, plan=plan, budget=budget.to_dict())

    async def _upsert_step(self, ctx: ExecutionContext, idx: int, step: PlanStep, status: str) -> None:
        if self.store is None or not hasattr(self.store, "upsert_step"):
            return
        await self.store.upsert_step(
            ctx.run_id, step.key, idx=idx, title=step.title, status=status,
            output={"text": step.output} if step.output else None,
        )

    async def _cancel_requested(self, ctx: ExecutionContext) -> bool:
        turn_bus = ctx.scratch.get("turn_bus")
        if turn_bus is None:
            return False
        try:
            return await turn_bus.is_cancelled(ctx.session_id)
        except Exception:
            return False

    def _user_text_of(self, ctx: ExecutionContext) -> str:
        return str(ctx.scratch.get("user_text") or "")
