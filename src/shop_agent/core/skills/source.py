"""技能来源：目前提供目录与包内目录两种，第三方可扩展（DB / HTTP）。

用法：
    registry = SkillRegistry.load(collect_skill_dirs([DirSource("./skills"), PackSource(pack)]))
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator, Protocol, runtime_checkable


@runtime_checkable
class SkillSource(Protocol):
    def skill_dirs(self) -> list[str]: ...


class DirSource:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)

    def skill_dirs(self) -> list[str]:
        return [self.path]


class PackSource:
    """从一个领域包对象上取 skills_dirs 字段。"""

    def __init__(self, pack) -> None:
        self.pack = pack

    def skill_dirs(self) -> list[str]:
        return list(getattr(self.pack, "skills_dirs", ()) or ())


def collect_skill_dirs(sources: list[SkillSource | str | Path] | None) -> list[str]:
    dirs: list[str] = []
    for source in sources or []:
        if isinstance(source, (str, Path)):
            dirs.append(str(source))
        else:
            dirs.extend(source.skill_dirs())
    return dirs


def iter_skill_files(dirs: list[str]) -> Iterator[Path]:
    for raw in dirs:
        root = Path(raw)
        if root.exists():
            yield from sorted(root.glob("*/SKILL.md"))
