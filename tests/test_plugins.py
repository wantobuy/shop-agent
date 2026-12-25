import pytest

from shop_agent import Pack
from shop_agent.core.plugins.manager import PluginManager


class Base(Pack):
    name = "base"


class Child(Pack):
    name = "child"
    depends = ("base",)
    prompt = "child prompt"


def test_dependency_order():
    resolved = PluginManager([Child(), Base()]).resolve()
    assert [p.name for p in resolved.packs] == ["base", "child"]
    assert resolved.prompt_parts == ["child prompt"]


def test_missing_dependency_rejected():
    with pytest.raises(ValueError, match="未注册"):
        PluginManager([Child()]).resolve()


def test_cycle_rejected():
    class A(Pack):
        name = "a"
        depends = ("b",)

    class B(Pack):
        name = "b"
        depends = ("a",)

    with pytest.raises(ValueError, match="成环"):
        PluginManager([A(), B()]).resolve()


def test_card_conflict_rejected():
    class C1(Pack):
        name = "c1"
        cards = {"product": object()}

    class C2(Pack):
        name = "c2"
        cards = {"product": object()}

    with pytest.raises(ValueError, match="卡片类型冲突"):
        PluginManager([C1(), C2()]).resolve()


def test_middleware_classified():
    from shop_agent import RateLimit

    resolved = PluginManager([Base(), RateLimit(3)]).resolve()
    assert len(resolved.middleware) == 1
    assert resolved.middleware[0].max_calls == 3
