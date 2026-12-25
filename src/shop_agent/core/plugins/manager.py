"""插件管理器：分类、依赖排序、合并、冲突检测。

规则：
- Pack 按 depends 拓扑排序（顺序影响 prompt 拼接与卡片覆盖）；
- 同名 card_type 且实现不同 -> 启动即报错，不静默；
- 非 Pack 一律视为 Middleware（鸭子类型）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..tools.policy import ToolPolicy
from .pack import Pack


@dataclass
class ResolvedPlugins:
    packs: list[Pack] = field(default_factory=list)
    middleware: list[Any] = field(default_factory=list)
    prompt_parts: list[str] = field(default_factory=list)
    skill_dirs: list[str] = field(default_factory=list)
    cards: dict[str, Any] = field(default_factory=dict)
    actions: dict[str, Any] = field(default_factory=dict)
    policy: ToolPolicy | None = None
    tools_include: list[str] = field(default_factory=list)


def is_pack(obj: Any) -> bool:
    return isinstance(obj, Pack) or (hasattr(obj, "name") and hasattr(obj, "cards"))


# 内置领域包注册表：from_config(pack="ecommerce") 用，按需导入避免轻量场景多装依赖
_BUILTIN_PACKS: dict[str, tuple[str, str]] = {
    "ecommerce": ("shop_agent.packs.ecommerce.pack", "EcommercePack"),
}


def build_pack(name: str, options: dict[str, Any] | None = None) -> Pack:
    """按名字装配内置领域包，options 是该包的构造参数。

    ecommerce 的 options 见 packs/ecommerce/pack.py 的 EcommerceConfig
    （payment_secret / token_store / token_ttl / payments）。
    """
    target = _BUILTIN_PACKS.get(name)
    if target is None:
        raise ValueError(f"未知的内置包: {name!r}（可用: {', '.join(sorted(_BUILTIN_PACKS))}）")
    module_name, cls_name = target
    module = __import__(module_name, fromlist=[cls_name])
    cls = getattr(module, cls_name)
    opts = dict(options or {})

    if name == "ecommerce":
        config_cls = getattr(module, "EcommerceConfig")
        return config_cls(**opts).build()
    return cls(**opts)


class PluginManager:
    def __init__(self, plugins: list[Any] | None = None) -> None:
        self.plugins = list(plugins or [])

    def _split(self) -> tuple[list[Pack], list[Any]]:
        packs = [p for p in self.plugins if is_pack(p)]
        middleware = [p for p in self.plugins if not is_pack(p)]
        return packs, middleware

    def _sort_packs(self, packs: list[Pack]) -> list[Pack]:
        by_name = {p.name: p for p in packs}
        ordered: list[Pack] = []
        seen: set[str] = set()
        visiting: set[str] = set()

        def visit(pack: Pack) -> None:
            if pack.name in seen:
                return
            if pack.name in visiting:
                raise ValueError(f"插件依赖成环: {pack.name}")
            visiting.add(pack.name)
            for dep in getattr(pack, "depends", ()) or ():
                if dep not in by_name:
                    raise ValueError(f"插件 {pack.name} 依赖未注册的 {dep}")
                visit(by_name[dep])
            visiting.discard(pack.name)
            seen.add(pack.name)
            ordered.append(pack)

        for pack in packs:
            visit(pack)
        return ordered

    def resolve(self) -> ResolvedPlugins:
        packs, middleware = self._split()
        ordered = self._sort_packs(packs)
        out = ResolvedPlugins(packs=ordered, middleware=list(middleware))

        for pack in ordered:
            text = pack.prompt_text()
            if text:
                out.prompt_parts.append(text)
            out.skill_dirs.extend(getattr(pack, "skills_dirs", ()) or ())
            out.tools_include.extend(pack.tools or ())
            for key, value in (pack.cards or {}).items():
                if key in out.cards and out.cards[key] is not value:
                    raise ValueError(f"卡片类型冲突: {key}（{pack.name}）")
                out.cards[key] = value
            out.actions.update(pack.actions or {})
            if pack.policy is not None:
                out.policy = pack.policy
            out.middleware.extend(pack.middleware or ())

        # 去重但保持顺序
        out.tools_include = list(dict.fromkeys(out.tools_include))
        out.skill_dirs = list(dict.fromkeys(out.skill_dirs))
        return out
