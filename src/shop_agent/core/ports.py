"""端口：框架只依赖协议，不依赖具体存储/追踪实现。

三个端口都是"可选实现、默认空实现"，这样轻量场景零配置可跑。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class TracePort(Protocol):
    """过程事件落盘（一轮对话内的 thinking / tool / text 序列）。"""

    async def record(self, session_id: str, run_id: str, event: dict[str, Any]) -> None: ...


@runtime_checkable
class LedgerPort(Protocol):
    """工具调用账本：谁在什么时候调了什么、结果如何。"""

    async def record_tool_call(
        self,
        run_id: str,
        session_id: str,
        name: str,
        args: dict[str, Any],
        ok: bool,
        latency_ms: int,
        error: str | None = None,
        idempotency_key: str | None = None,
    ) -> None: ...

    async def find_tool_call(
        self, session_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        """按幂等键回查已提交的调用；命中即视为已执行，不再重复执行。"""
        ...


@runtime_checkable
class RunStorePort(Protocol):
    """整轮结果的快照（用于重进会话时恢复卡片）。"""

    async def save(self, run_id: str, session_id: str, events: list[dict[str, Any]]) -> None: ...

    async def load(self, run_id: str) -> list[dict[str, Any]]: ...

    async def start(self, run_id: str, session_id: str) -> None:
        """开流即占位为 running，崩溃后能看出这轮存在但没跑完。"""
        ...

    async def finish(self, run_id: str, status: str = "done") -> None:
        """收尾更新最终状态（done / error / paused / cancelled）。"""
        ...


@runtime_checkable
class ApprovalPort(Protocol):
    """人工确认（支付 / 退款 / 高风险动作）的落库端口。

    pack 只负责「发起审批」，决策由宿主/用户完成；状态机 pending -> approved / rejected。
    """

    async def save_approval(
        self,
        approval_id: str,
        run_id: str | None,
        kind: str,
        title: str = "",
        payload: dict[str, Any] | None = None,
        status: str = "pending",
        nonce: str | None = None,
        owner: str | None = None,
        expires_in: int | None = None,
    ) -> None: ...

    async def get_approval_by_nonce(
        self, nonce: str, owner: str | None = None
    ) -> dict[str, Any] | None: ...

    async def decide_approval(
        self, approval_id: str, status: str, decided_by: str | None = None
    ) -> bool: ...


class NullTrace:
    async def record(self, session_id: str, run_id: str, event: dict[str, Any]) -> None:
        return None


class NullLedger:
    async def record_tool_call(self, run_id: str, session_id: str, name: str, args: dict[str, Any],
                               ok: bool, latency_ms: int, error: str | None = None,
                               idempotency_key: str | None = None) -> None:
        return None

    async def find_tool_call(
        self, session_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        return None


class NullRunStore:
    async def save(self, run_id: str, session_id: str, events: list[dict[str, Any]]) -> None:
        return None

    async def load(self, run_id: str) -> list[dict[str, Any]]:
        return []

    async def start(self, run_id: str, session_id: str) -> None:
        return None

    async def finish(self, run_id: str, status: str = "done") -> None:
        return None


class NullApproval:
    async def save_approval(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def get_approval_by_nonce(
        self, nonce: str, owner: str | None = None
    ) -> dict[str, Any] | None:
        return None

    async def decide_approval(
        self, approval_id: str, status: str, decided_by: str | None = None
    ) -> bool:
        return False


@dataclass
class Ports:
    trace: TracePort = field(default_factory=NullTrace)
    ledger: LedgerPort = field(default_factory=NullLedger)
    run_store: RunStorePort = field(default_factory=NullRunStore)
    approval: ApprovalPort = field(default_factory=NullApproval)


def ports_for_store(store: Any) -> Ports:
    """按存储实际能力装配端口（不再需要宿主手写胶水）。

    SqlStore 四个端口都实现；CachedStore 只缓存消息，这里剥一层取权威存储。
    """
    target = getattr(store, "primary", store)
    ports = Ports()
    if isinstance(target, TracePort):
        ports.trace = target
    if isinstance(target, LedgerPort):
        ports.ledger = target
    if isinstance(target, RunStorePort):
        ports.run_store = target
    if isinstance(target, ApprovalPort):
        ports.approval = target
    return ports
