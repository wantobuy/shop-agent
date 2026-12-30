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


def _render_context_block(context: dict[str, Any]) -> str:
    """把本轮上下文字典渲染成 system prompt 里的权威上下文块。

    key 用原样（如 user_product_refs / recent_products），value 用 JSON
    保证结构化数据（列表/嵌套对象）对模型可读；空值整体不渲染。
    """
    items: list[str] = []
    for key, value in context.items():
        if value is None or value == "" or value == [] or value == {}:
            continue
        try:
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            rendered = str(value)
        items.append(f"{key}={rendered}")
    if not items:
        return ""
    return (
        "【本轮上下文】以下为权威数据（来自宿主交互或工具返回值，非对话历史猜测）：\n"
        + "\n".join(items)
        + "\n如需引用其中实体（如 SKU），直接使用上述值，禁止编造或重新搜索同类实体。"
    )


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

        # 本轮上下文块：宿主通过 stream(context={...}) 注入的权威数据
        # （如 user_product_refs），以及框架自动沉淀的 session 上下文
        # （如 recent_products，由工具 extractor 产出）。与偏好块同级，
        # 模型应把它当「已知事实」直接使用，禁止再去搜索/猜测对应实体。
        turn_context = _render_context_block(ctx.scratch.get("context") or {})
        if turn_context:
            system = f"{system}\n\n{turn_context}"

        if preferences:
            system = (
                f"{system}\n\n【用户偏好】{json.dumps(preferences, ensure_ascii=False, default=str)}\n"
                "回答时优先遵守上述偏好（预算、尺码、口味等），与用户本轮说法冲突时以本轮为准。"
            )

        if self.skills and len(self.skills):
            system = (system + "\n\n" + self.skills.catalog_prompt()).strip()
            # 前端按钮 action 优先：用户点「解读/对比/议价」按钮时直接指定 skill，
            # 避免编辑后的文本偶然包含其他 skill 关键词导致路由错误
            action_hint = (ctx.scratch.get("context") or {}).get("_action")
            skill = None
            if action_hint:
                # action 值与 skill name 对齐：compare→compare_skill, interpret→interpret_skill
                candidate_name = f"{action_hint}_skill"
                skill = self.skills.get(candidate_name)
            if skill is None:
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
