"""上下文组装：把 prompt、历史、技能、工具合成一次调用的输入。

这是"一轮对话开始前"唯一需要看的地方。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from ..context import ExecutionContext
from ..skills.registry import SkillRegistry
from ..store.base import Message
from ..tools.registry import ToolSet
from .history import HistoryWindow
from .prompt import PromptStack

# 还原工具痕迹的轮数：默认带上最近 2 轮的 tool_calls + tool 结果，
# 更早的轮次只保留文本，避免历史里堆满工具原始数据
TOOL_TRACE_TURNS = 2

logger = logging.getLogger("shop_agent.context")
OMITTED_TOOL_RESULT = "（历史工具结果已省略）"


@dataclass
class BuiltContext:
    messages: list[Any]
    toolset: ToolSet
    active_skill: str | None
    system_prompt: str


class ContextBuilder:
    def __init__(
        self,
        prompt: PromptStack,
        history: HistoryWindow | None = None,
        skills: SkillRegistry | None = None,
        toolset: ToolSet | None = None,
        trace_turns: int = TOOL_TRACE_TURNS,
    ) -> None:
        self.prompt = prompt
        self.history = history or HistoryWindow()
        self.skills = skills
        self.toolset = toolset or ToolSet()
        self.trace_turns = trace_turns

    def build(
        self,
        ctx: ExecutionContext,
        history: list[Message],
        user_text: str,
        preferences: dict[str, Any] | None = None,
    ) -> BuiltContext:
        system = self.prompt.render(ctx)
        toolset = self.toolset
        active_skill = None

        if preferences:
            system = (
                f"{system}\n\n【用户偏好】{json.dumps(preferences, ensure_ascii=False, default=str)}\n"
                "回答时优先遵守上述偏好（预算、尺码、口味等），与用户本轮说法冲突时以本轮为准。"
            )

        if self.skills and len(self.skills):
            system = (system + "\n\n" + self.skills.catalog_prompt()).strip()
            skill = self.skills.select(user_text)
            if skill is not None:
                active_skill = skill.name
                system = f"{system}\n\n{skill.to_prompt()}"
                before = len(toolset)
                if skill.tools:
                    narrowed = toolset.filter(include=list(skill.tools))
                    if len(narrowed):
                        toolset = narrowed
                # 意图=命中的技能；收窄后的工具数直接决定模型这一轮能做什么
                logger.debug(
                    "[route] 意图/技能=%s 工具 %d→%d 匹配文本=%s",
                    active_skill, before, len(toolset), user_text[:40],
                )
            else:
                logger.debug(
                    "[route] 未命中技能，沿用全量工具=%d 文本=%s",
                    len(toolset), user_text[:40],
                )

        messages: list[Any] = [SystemMessage(content=system)] if system else []
        messages.extend(_to_lc_history(self.history.apply(history), self.trace_turns))
        messages.append(HumanMessage(content=user_text))

        return BuiltContext(
            messages=messages,
            toolset=toolset,
            active_skill=active_skill,
            system_prompt=system,
        )


def _to_lc_history(history: list[Message], trace_turns: int) -> list[Any]:
    """历史 Message → LangChain 消息，带最近 N 轮的工具痕迹。

    只保留窗口内的 tool_calls / tool 结果；更早的轮次退化成纯文本，
    既让模型能复用上一轮查到的数据，又不把历史撑爆。
    """
    cut = _trace_cut(history, trace_turns)
    out: list[Any] = []
    for idx, msg in enumerate(history):
        keep_trace = idx >= cut
        if msg.role == "user":
            out.append(HumanMessage(content=msg.content))
        elif msg.role == "assistant":
            calls = _valid_calls(msg.tool_calls) if keep_trace else []
            out.append(AIMessage(content=msg.content, tool_calls=calls))
        elif msg.role == "tool" and keep_trace:
            out.append(
                ToolMessage(content=msg.content, tool_call_id=msg.tool_call_id or "")
            )
    return _sanitize_tool_pairs(out)


def _trace_cut(history: list[Message], trace_turns: int) -> int:
    """倒数第 N 个 user 消息的位置；它之前的历史不再带工具痕迹。"""
    if trace_turns <= 0:
        return len(history)
    seen = 0
    for idx in range(len(history) - 1, -1, -1):
        if history[idx].role == "user":
            seen += 1
            if seen >= trace_turns:
                return idx
    return 0


def _valid_calls(calls: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for call in calls or []:
        if not isinstance(call, dict):
            continue
        call_id = str(call.get("id") or "")
        name = str(call.get("name") or "")
        if not call_id or not name:
            continue
        out.append({"id": call_id, "name": name, "args": call.get("args") or {}})
    return out


def _sanitize_tool_pairs(messages: list[Any]) -> list[Any]:
    """保证 tool_calls 与 tool 消息严格配对。

    模型接口要求：每个 tool_call 后面必须有对应 tool_call_id 的结果。
    历史被截断/工具中途失败时会出现孤儿，这里补占位或丢弃，避免请求直接报 400。
    """
    out: list[Any] = []
    pending: list[str] = []

    def flush() -> None:
        for call_id in list(pending):
            out.append(ToolMessage(content=OMITTED_TOOL_RESULT, tool_call_id=call_id))
        pending.clear()

    for msg in messages:
        if isinstance(msg, AIMessage) and msg.tool_calls:
            flush()
            pending.extend(str(c.get("id")) for c in msg.tool_calls)
            out.append(msg)
        elif isinstance(msg, ToolMessage):
            if msg.tool_call_id in pending:
                pending.remove(msg.tool_call_id)
                out.append(msg)
            # 孤儿 tool 消息直接丢弃：没有对应 tool_call，接口会拒绝
        else:
            flush()
            out.append(msg)
    flush()
    return out
