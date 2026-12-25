"""HTTP 宿主：把 ShopAgent 暴露成标准的会话 + SSE 接口。

不属于框架内核，可以完全不用（直接调 agent.stream 也行）。
`create_app` 是最简 demo；要上生产用 `install_agent_api`（租约/重连/停止/回放/审批）。
"""
from .create_app import create_app
from .kit import install_agent_api
from .router import create_router

__all__ = ["create_app", "create_router", "install_agent_api"]
