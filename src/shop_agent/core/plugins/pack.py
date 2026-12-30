"""领域包：把"带代码的可复用能力"打包，装包即用，不改框架。

一个 Pack 能贡献 6 类东西：prompt / skills / 工具白名单 / 卡片 / 动作 / 钩子。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..context import ExecutionContext
from ..protocol import Block
from ..runner.base import RunState
from ..tools.policy import ToolPolicy


class ToolContractError(RuntimeError):
    """装配期契约不满足：pack 声明的必需工具在当前工具集里找不到。"""


class Pack:
    name: str = "pack"
    depends: tuple[str, ...] = ()

    prompt: str = ""                     # 文本，或一个存在的 .md 文件路径
    skills_dirs: tuple[str, ...] = ()    # 包内 skills 目录
    tools: tuple[str, ...] = ()          # 需要哪些工具（glob），空表示全部
    # 必需工具（glob）：装配时校验，缺失即说明 MCP 侧改名/漏配
    required_tools: tuple[str, ...] = ()
    cards: dict[str, Any] = {}           # card_type -> schema/类
    actions: dict[str, Any] = {}         # action id -> 定义
    policy: ToolPolicy | None = None
    middleware: tuple[Any, ...] = ()

    def prompt_text(self) -> str:
        if self.prompt and self.prompt.endswith(".md") and Path(self.prompt).exists():
            return Path(self.prompt).read_text(encoding="utf-8").strip()
        return (self.prompt or "").strip()

    async def before_run(self, ctx: ExecutionContext, state: RunState) -> None:
        """一轮开始前：预取、注入上下文等。"""

    async def after_run(self, ctx: ExecutionContext, state: RunState) -> list[Block]:
        """一轮结束后：把结果转成卡片等富内容。"""
        return []

    async def snapshot(self, ctx: ExecutionContext, state: RunState) -> dict[str, Any]:
        """一轮结束后：贡献会话级状态片段（购物车/订单/地址簿等），框架合并后下发 state。

        只放「跨轮有意义」的状态，不要把本轮卡片再塞一遍——卡片走 after_run 的 Block。
        """
        return {}

    def render(self, result: Any) -> list[Block]:
        """工具结果 -> Block。默认不渲染。"""
        return []

    def postprocess_toolset(self, toolset: Any) -> None:
        """toolset 装配后钩子：pack 可给特定工具挂 context_extract 等元数据。

        原地修改 toolset（如 spec.context_extract = ...），无返回值。
        用途：把工具返回值里的关键实体（如商品列表）沉淀进本轮上下文，
        模型后续轮次的 system prompt 能直接读到，不用从历史工具结果猜。
        """
        return None
