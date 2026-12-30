"""工具调用策略：把原来硬编码的常量（如搜索最多 3 次）变成可配置策略。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from fnmatch import fnmatch

from ..context import ExecutionContext

_COUNT_KEY = "_tool_counts"
_SEEN_KEY = "_tool_seen"
_GLOBAL_KEY = "_tool_global_counts"

# InjectArgs 中间件会把这些字段注入 args，但它们不是模型调用的意图部分——
# 同一 query 搜两次（跨步骤），注入的 agent_user_ref 相同，dedupe 签名必须剥离它，
# 否则两次签名不一致、跨步骤重复搜索永远拦不住。
_INJECTED_KEYS = frozenset({"agent_user_ref", "agent_code", "agent_tenant"})


def _signature(name: str, args: dict | None) -> str:
    clean = {
        k: v for k, v in (args or {}).items()
        if k not in _INJECTED_KEYS
    }
    return f"{name}:{json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str)}"


@dataclass
class ToolPolicy:
    max_calls: int | None = None          # 单步骤内总量上限（plan 每步 reset_counts 会清零）
    watch: tuple[str, ...] = ()           # 只统计匹配这些模式（glob）的工具
    deny: tuple[str, ...] = ()            # 直接禁用（glob）
    message: str = ""                     # 触发上限时给模型的提示
    # 相同入参重复调用直接拦回（只对 watch 里声明的工具生效）：
    # 模型最常犯的错是换个说法反复搜同一个词，与其等它撞上限，不如第一遍就告诉它用已有结果
    dedupe: bool = True
    # 跨步骤全局预算：plan 每步会 reset_counts，但全局计数不清，
    # 防止「8 步 × 每步 8 次搜索 = 64 次」的失控。None=不启用。
    global_max_calls: int | None = None
    global_message: str = "本轮整体搜索次数已用完，请基于已有结果汇总，不要再调用搜索工具"

    def _watched(self, name: str) -> bool:
        return not self.watch or any(fnmatch(name, p) for p in self.watch)

    def _seen(self, ctx: ExecutionContext) -> set[str]:
        return ctx.scratch.setdefault(_SEEN_KEY, set())

    def _global_counts(self, ctx: ExecutionContext) -> dict:
        return ctx.scratch.setdefault(_GLOBAL_KEY, {})

    def reject_reason(
        self, ctx: ExecutionContext, name: str, args: dict | None = None
    ) -> str | None:
        if self.deny and any(fnmatch(name, p) for p in self.deny):
            return f"工具 {name} 已被策略禁用"
        if not self._watched(name):
            return None
        if self.dedupe and self.watch and _signature(name, args) in self._seen(ctx):
            return f"{name} 用相同条件已执行过，请直接使用上面的结果回答，不要重复调用"
        # 全局预算先于单步检查：单步 reset 后全局仍累计，这是 plan 场景的真正天花板
        if self.global_max_calls is not None:
            g_counts = self._global_counts(ctx)
            if g_counts.get(name, 0) >= self.global_max_calls:
                return self.global_message
        if self.max_calls is None:
            return None
        counts = ctx.scratch.setdefault(_COUNT_KEY, {})
        if counts.get(name, 0) >= self.max_calls:
            return self.message or f"本轮 {name} 已调用 {self.max_calls} 次，请用已有结果作答"
        return None

    def note(self, ctx: ExecutionContext, name: str, args: dict | None = None) -> None:
        if not self._watched(name):
            return
        if self.dedupe and self.watch:
            self._seen(ctx).add(_signature(name, args))
        # 全局计数永远累加，不受 reset_counts 影响
        g_counts = self._global_counts(ctx)
        g_counts[name] = g_counts.get(name, 0) + 1
        counts = ctx.scratch.setdefault(_COUNT_KEY, {})
        counts[name] = counts.get(name, 0) + 1

    def reset_counts(self, ctx: ExecutionContext, clear_seen: bool = False) -> None:
        """默认只清空次数，不清 dedupe：PlanRunner 每个步骤拿到一份新预算。

        重规划时传 clear_seen=True：上一步已经失败，之前拦重复的 seen 记录
        会让重试连同样的查询都发不出去。
        """
        ctx.scratch.pop(_COUNT_KEY, None)
        if clear_seen:
            ctx.scratch.pop(_SEEN_KEY, None)
