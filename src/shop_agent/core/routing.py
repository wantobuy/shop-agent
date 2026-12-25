"""路由决策：把"这句话该怎么处理"从 LLM 手里拿回来。

规则短路优先，未命中再交给 fallback（可以是 LLM 分类器）。这样常见意图
（加购、退款、查订单）不依赖模型判断，既稳又省一次调用。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class RouteDecision:
    intent: str = "chat"
    paradigm: str = "react"
    skill: str | None = None
    max_turns: int = 6
    risk_level: str = "R0"        # R0 只读 / R1 写 / R2 花钱
    constraints: dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.5
    reason: str = ""


@dataclass
class Rule:
    name: str
    patterns: tuple[str, ...] = ()      # 任一命中即触发
    intent: str = "chat"
    paradigm: str = "react"
    skill: str | None = None
    risk_level: str = "R0"
    max_turns: int = 6
    constraints: dict[str, Any] = field(default_factory=dict)

    def match(self, text: str) -> bool:
        return bool(self.patterns) and any(p in (text or "") for p in self.patterns)

    def to_decision(self) -> RouteDecision:
        return RouteDecision(
            intent=self.intent,
            paradigm=self.paradigm,
            skill=self.skill,
            max_turns=self.max_turns,
            risk_level=self.risk_level,
            constraints=dict(self.constraints),
            confidence=0.9,
            reason=f"rule:{self.name}",
        )


@runtime_checkable
class Router(Protocol):
    async def decide(self, ctx: Any, state: Any, text: str) -> RouteDecision: ...


# 风险等级到范式的硬约束：花钱类操作必须走 plan（可断点、可审批）
RISK_PARADIGM = {"R2": "plan_execute"}


class RuleRouter:
    """规则优先，未命中交给 fallback；风险等级可强制升级范式。"""

    def __init__(
        self,
        rules: list[Rule] | None = None,
        fallback: Router | None = None,
        default: RouteDecision | None = None,
    ) -> None:
        self.rules = list(rules or [])
        self.fallback = fallback
        self.default = default or RouteDecision()

    async def decide(self, ctx: Any, state: Any, text: str) -> RouteDecision:
        for rule in self.rules:
            if rule.match(text):
                return self._apply_risk(rule.to_decision())

        if self.fallback is not None:
            return self._apply_risk(await self.fallback.decide(ctx, state, text))

        return self._apply_risk(RouteDecision(**self.default.__dict__))

    @staticmethod
    def _apply_risk(decision: RouteDecision) -> RouteDecision:
        forced = RISK_PARADIGM.get(decision.risk_level)
        if forced and decision.paradigm != forced:
            decision.constraints = {**decision.constraints, "paradigm_forced_by_risk": True}
            decision.paradigm = forced
        return decision
