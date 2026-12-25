"""技能注册表：SKILL.md 的加载、校验、选择。

skill = 提示词片段 + 可用工具白名单 + 触发词，**不需要写代码**。
支持多目录（后者覆盖前者），并在启动时做冲突/工具存在性校验。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("shop_agent.skills")

try:
    import yaml
except ImportError:  # PyYAML 可选
    yaml = None


@dataclass
class Skill:
    name: str
    description: str = ""
    triggers: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    body: str = ""
    path: str = ""

    def to_prompt(self) -> str:
        return (
            f"【当前内部执行模式：{self.name}（不是工具名，禁止作为工具调用）】\n"
            f"{self.description}\n\n{self.body}"
        ).strip()

    def plan_prompt(self, tools: list[str] | None = None) -> str:
        """规划用的精简摘要：只给目标与工具边界，不带正文的输出格式要求。

        tools 传本轮实际可用工具，避免技能声明了但当前 MCP 未暴露的工具也出现在规划里。
        """
        names = list(tools) if tools is not None else self.tools
        tools_text = "、".join(names) or "（不限）"
        return f"当前技能：{self.name}\n技能目标：{self.description}\n技能可用工具：{tools_text}"


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta_text, body = parts[1], parts[2].lstrip("\n")
    if yaml is None:
        return {}, body
    return (yaml.safe_load(meta_text) or {}), body


class SkillRegistry:
    def __init__(self, skills: dict[str, Skill] | None = None) -> None:
        self._skills: dict[str, Skill] = dict(skills or {})

    def __len__(self) -> int:
        return len(self._skills)

    @property
    def names(self) -> list[str]:
        return list(self._skills)

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name)

    @classmethod
    def load(
        cls,
        dirs: list[str | Path] | str | Path | None,
        available_tools: set[str] | None = None,
        strict: bool = False,
    ) -> "SkillRegistry":
        if dirs is None:
            return cls()
        if not isinstance(dirs, list):
            dirs = [dirs]
        if not dirs:
            return cls()

        skills: dict[str, Skill] = {}
        for raw in dirs:
            root = Path(raw)
            if not root.exists():
                logger.warning("[skills] 目录不存在，已跳过: %s", root)
                continue
            for md in sorted(root.glob("*/SKILL.md")):
                try:
                    meta, body = _parse_frontmatter(md.read_text(encoding="utf-8"))
                except OSError as exc:
                    logger.error("[skills] 读取失败 %s: %s", md, exc)
                    continue
                name = str(meta.get("name") or md.parent.name)
                if name in skills:
                    message = f"[skills] 同名技能覆盖: {name}（{md}）"
                    if strict:
                        raise ValueError(message)
                    logger.warning(message)
                tools = list(meta.get("tools") or [])
                if available_tools is not None:
                    missing = [t for t in tools if t not in available_tools]
                    if missing:
                        message = f"[skills] {name} 引用了不存在的工具: {missing}"
                        if strict:
                            raise ValueError(message)
                        logger.warning(message)
                skills[name] = Skill(
                    name=name,
                    description=str(meta.get("description") or ""),
                    triggers=list(meta.get("triggers") or []),
                    tools=tools,
                    body=body,
                    path=str(md),
                )
        if not skills:
            logger.warning("[skills] 未加载到任何技能，目录: %s", dirs)
        return cls(skills)

    def select(self, text: str) -> Skill | None:
        """按触发词命中数选技能，同分取先加载的。"""
        best: tuple[int, Skill] | None = None
        for skill in self._skills.values():
            hits = sum(1 for kw in skill.triggers if kw and kw in (text or ""))
            if hits and (best is None or hits > best[0]):
                best = (hits, skill)
        return best[1] if best else None

    def catalog_prompt(self) -> str:
        if not self._skills:
            return ""
        lines = ["## 内部执行模式（系统自动匹配，不是工具，禁止调用下面这些名字）"]
        for skill in self._skills.values():
            # 不列技能的工具名：命中某个技能后工具会被收窄，
            # 提前把别的技能的工具名写进 prompt 会让模型去调不存在的工具
            lines.append(f"- {skill.name}：{skill.description}")
        return "\n".join(lines)
