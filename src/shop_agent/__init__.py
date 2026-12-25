"""shop_agent：轻量电商 Agent 框架。

对外只承诺四件事：
- ShopAgent：装配 + stream/invoke
- AgentEvent / Block：前后端通信协议
- Pack / Middleware：插件扩展点
- Ports / SessionStore：可替换的存储与追踪
"""
from .adapters.llm import build_llm
from .adapters.mcp import MCPServerSpec, MCPToolSource
from .adapters.python import FunctionToolSource, tool
from .agent import Result, ShopAgent
from .core.context import ExecutionContext
from .core.contextbuild.history import HistoryWindow
from .core.contextbuild.prompt import PromptStack
from .core.gate import UpstreamGate
from .core.plugins.middleware import Audit, Forbid, InjectArgs, Middleware, RateLimit, Retry
from .core.plugins.pack import Pack, ToolContractError
from .core.ports import ApprovalPort, LedgerPort, Ports, RunStorePort, TracePort, ports_for_store
from .core.protocol import (
    PROTOCOL_VERSION,
    Action,
    AgentEvent,
    Approval,
    Block,
    BlockEvent,
    Done,
    ErrorEvent,
    Plan,
    Route,
    SessionStarted,
    StateEvent,
    Task,
    TextDelta,
    Thinking,
    ToolEnd,
    ToolStart,
    to_wire,
)
from .core.routing import RouteDecision, Router, Rule, RuleRouter
from .core.runner.base import Paradigm, RunState
from .core.skills.registry import Skill, SkillRegistry
from .core.store import (
    CachedStore,
    FileStore,
    MemoryStore,
    Message,
    SessionMeta,
    SessionOwnershipError,
    SessionStore,
    StatefulStore,
    make_store,
)
from .core.tools.pipeline import ToolCall, ToolPipeline, ToolResult
from .core.tools.policy import ToolPolicy
from .core.tools.registry import ToolSet, ToolSource, ToolSpec, build_toolset

__version__ = "0.1.0"

__all__ = [
    "Action",
    "AgentEvent",
    "Approval",
    "ApprovalPort",
    "Audit",
    "Block",
    "BlockEvent",
    "CachedStore",
    "Done",
    "ErrorEvent",
    "ExecutionContext",
    "FileStore",
    "Forbid",
    "FunctionToolSource",
    "HistoryWindow",
    "InjectArgs",
    "LedgerPort",
    "MCPServerSpec",
    "MCPToolSource",
    "MemoryStore",
    "Message",
    "Middleware",
    "PROTOCOL_VERSION",
    "Pack",
    "Paradigm",
    "Plan",
    "Ports",
    "PromptStack",
    "RateLimit",
    "Result",
    "Retry",
    "Route",
    "RouteDecision",
    "Router",
    "Rule",
    "RuleRouter",
    "RunState",
    "RunStorePort",
    "SessionMeta",
    "SessionOwnershipError",
    "SessionStarted",
    "SessionStore",
    "ShopAgent",
    "Skill",
    "SkillRegistry",
    "StateEvent",
    "StatefulStore",
    "Task",
    "TextDelta",
    "Thinking",
    "ToolEnd",
    "ToolCall",
    "ToolContractError",
    "ToolPipeline",
    "ToolPolicy",
    "ToolResult",
    "ToolSet",
    "ToolSource",
    "ToolSpec",
    "ToolStart",
    "TracePort",
    "UpstreamGate",
    "build_llm",
    "build_toolset",
    "make_store",
    "ports_for_store",
    "to_wire",
    "tool",
]
