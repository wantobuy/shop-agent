"""执行上下文：所有隐式状态显式化。

替代原实现里的 ContextVar 传递（agent_user_ref / agent_code）。
好处：并发安全、可测试、多租户多 MCP 不会串。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .ports import ApprovalPort, NullApproval, NullTrace, TracePort


@dataclass
class ExecutionContext:
    session_id: str
    user_ref: str | None = None
    tenant: str | None = None          # 例如 agent_code / 店铺 slug
    owner: str | None = None           # 会话归属标识，形如 "{tenant}:{user_ref}"
    run_id: str = ""
    trace: TracePort = field(default_factory=NullTrace)
    # 审批落库端口：pack 发起支付/退款确认时写 pending 记录
    approval: ApprovalPort = field(default_factory=NullApproval)
    # 动态请求头，MCPToolSource.headers(ctx) 可读，用于按租户切换鉴权
    headers: dict[str, str] = field(default_factory=dict)
    # 本轮可变状态（技能计数、限额计数等），生命周期 = 一轮
    scratch: dict[str, Any] = field(default_factory=dict)

    def child(self, **overrides: Any) -> "ExecutionContext":
        data = {
            "session_id": self.session_id,
            "user_ref": self.user_ref,
            "tenant": self.tenant,
            "owner": self.owner,
            "run_id": self.run_id,
            "trace": self.trace,
            "approval": self.approval,
            "headers": dict(self.headers),
            "scratch": dict(self.scratch),
        }
        data.update(overrides)
        return ExecutionContext(**data)
