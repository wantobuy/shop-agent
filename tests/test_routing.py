
from shop_agent import RouteDecision, Rule, RuleRouter


class FakeFallback:
    def __init__(self) -> None:
        self.called = False

    async def decide(self, ctx, state, text):
        self.called = True
        return RouteDecision(intent="chat", paradigm="none", confidence=0.4, reason="llm")


async def test_rule_short_circuit():
    fallback = FakeFallback()
    router = RuleRouter(
        rules=[
            Rule(name="cart", patterns=("加入购物车", "加购"), intent="cart", paradigm="react", risk_level="R1"),
            Rule(name="refund", patterns=("退款", "退货"), intent="refund", paradigm="plan_execute", risk_level="R2"),
        ],
        fallback=fallback,
    )
    decision = await router.decide(None, None, "帮我把这个加入购物车")
    assert decision.intent == "cart"
    assert decision.risk_level == "R1"
    assert decision.reason == "rule:cart"
    assert fallback.called is False


async def test_fallback_used_when_no_rule():
    fallback = FakeFallback()
    router = RuleRouter(rules=[Rule(name="cart", patterns=("加购",), intent="cart")], fallback=fallback)
    decision = await router.decide(None, None, "你好呀")
    assert fallback.called is True
    assert decision.paradigm == "none"


async def test_risk_forces_plan_paradigm():
    router = RuleRouter(rules=[Rule(name="pay", patterns=("支付",), intent="pay", risk_level="R2")])
    decision = await router.decide(None, None, "帮我支付")
    assert decision.paradigm == "plan_execute"
    assert decision.constraints.get("paradigm_forced_by_risk") is True


async def test_default_when_no_rule_and_no_fallback():
    router = RuleRouter()
    decision = await router.decide(None, None, "随便说说")
    assert decision.intent == "chat"
    assert decision.paradigm == "react"
