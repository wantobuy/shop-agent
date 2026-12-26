# 更新日志

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## [0.1.1] - 2026-12-26

### 变更

- PyPI 包名调整为 `wantobuy-shop-agent`（导入名 `shop_agent` 保持不变）。
- README 精简为门面版，文档统一收口至官网文档中心；所有文档链接改为绝对 URL，
  修复 PyPI 项目页相对链接 404 的问题。

### 新增

- 示例：`mock_mcp_server.py`（离线 mock MCP Server）与 `10_buyer_auth.py`（买家认证流程示例）。
- MCP 业务错误友好提示：`scope_required` 等权限/参数错误以可读提示返回给模型，传输层错误仍交由连接池重连。

## [0.1.0] - 2026-12-25

首个公开版本。

### 新增

- 内核：`ShopAgent`（`stream` / `run` / `from_config`）、`AgentEvent` 事件协议、
  `LoopRunner` 与 `PlanRunner` 两种推理范式。
- 工具：`ToolSource`（MCP / 本地函数）、`ToolSet` 收窄、`ToolPipeline`
  中间件与策略、`UpstreamGate` 并发闸门。
- 上下文：`ContextBuilder`、`PromptStack`、`HistoryWindow`、`SkillRegistry`
  （Markdown 技能，按触发词注入并收窄工具）。
- 存储：`memory` / `file` / `redis` / `postgres` / `postgres|redis`，
  `ports_for_store()` 自动装配 trace / 账本 / run 快照 / 审批四个端口。
- 领域包：`EcommercePack`（商品卡、购物车卡、技能、支付护栏）。
- HTTP 宿主：`create_app`（demo）与 `install_agent_api`（会话 CRUD、SSE、
  断线重连、停止、回放、审批）。
- 示例：`examples/00`~`09`，含官方 MCP、卡片、技能、中间件、存储、
  自定义 MCP Server、自定义 Pack、完整购物链路。
  另含离线 `mock_mcp_server.py`（工具名与官方一致，零 Key 走通 MCP 协议），
  以及进阶参考 `10_buyer_auth.py`（终端买家注册与购物车迁移流程演示）。
- 工具容错：MCP 业务权限错误（如 `scope_required:*`）自动转成可读提示返回给模型，
  不再直接抛异常中断对话；传输层断线/超时交由连接池自动重连。
- 文档：`docs/` 下 8 篇，mkdocs 站内可构建；示例说明区分「零 Key 本地跑」与「官方 MCP」两条路径。
