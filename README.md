# shop-agent

轻量电商 Agent 框架：接一个 MCP 就能跑起来，需要时再逐层加能力。

## 文档

- [快速开始](docs/quickstart.md)
- [MCP 接入](docs/mcp.md)
- [Skill](docs/skills.md)
- [存储](docs/storage.md)
- [扩展点](docs/extending.md)
- [最小前端](docs/web.md)

接 WanToBuy 官方 MCP 的注册、Key 和 Endpoint 说明见
[开发者文档](https://developers.wantobuy.com.cn/docs/quickstart)。

## 为什么轻

框架只依赖四个内聚点：**模型 + 工具 + 一轮循环 + 事件流**。存储、推理范式、卡片、支付全部是可插拔的。

```mermaid
flowchart TB
    subgraph APP["应用层（你的产品）"]
        A1["多租户宿主 / 鉴权"]
        A2["前端 SSE / WebSocket"]
        A3["支付确认 / 审批"]
    end

    subgraph SA["shop-agent 框架"]
        direction TB
        E["ShopAgent.stream() → AgentEvent"]
        subgraph CORE["核心模块"]
            direction LR
            C1["上下文<br/>ContextBuilder<br/>PromptStack · HistoryWindow<br/>SkillRegistry"]
            C2["推理<br/>Paradigm<br/>LoopRunner / PlanRunner"]
            C3["工具<br/>ToolSet + ToolPipeline<br/>Middleware · Policy · Gate"]
        end
        C4["存储 SessionStore / StatefulStore<br/>memory · file · redis · postgres"]
        C5["端口 Ports<br/>trace · ledger · run · approval"]
        P["事件协议 AgentEvent<br/>text.delta · block · tool.* · done · error"]
    end

    subgraph TOOLS["工具层（ToolSource）"]
        T1["官方 MCP 单店"]
        T2["官方 MCP 全局"]
        T3["自定义 MCP / 本地函数"]
    end

    M["模型（OpenAI 兼容）<br/>vLLM · DeepSeek · GPT"]

    APP -->|"stream()"| E
    P -->|"AgentEvent"| APP
    E --> CORE
    CORE --> C4
    CORE --> C5
    CORE --> P
    C3 <-->|"list_tools / invoke"| TOOLS
    C2 <-->|"bind_tools + stream"| M
```

扩展点：改配置（模型 / MCP / 存储 / 范式）、写 Middleware（重试、限流、审计）、
写 Pack（行业卡片与技能）、写 Paradigm（并行、多 agent）——都不需要改框架内核。

| | L1 轻量 | L2 标准 | L3 完整 |
|---|---|---|---|
| 场景 | 脚本 / 个人工具 | 小产品 | 多租户平台 |
| 存储 | memory / file | redis / postgres | 业务库 + 审计 |
| 协议 | text | text + card | + action / 审批 |
| 范式 | none / react | + plan_execute | + 自定义 |

## 安装

```bash
pip install shop-agent                 # 内核
pip install "shop-agent[mcp]"          # 接 MCP
pip install "shop-agent[openai]"       # OpenAI 兼容模型
pip install "shop-agent[redis]"        # Redis 会话存储
pip install "shop-agent[postgres]"     # Postgres 会话存储
pip install "shop-agent[server]"       # FastAPI + uvicorn 宿主
```

## 30 行接入

```python
import asyncio
from shop_agent import ShopAgent, MCPToolSource

async def main():
    agent = ShopAgent(
        llm={"provider": "openai", "model": "gpt-4o-mini", "api_key": "sk-..."},
        tools=MCPToolSource(url="https://api.example.com/mcp",
                            headers={"Authorization": "Bearer <key>"}),
        store="file://./data",
    )
    async for event in agent.stream("session-1", "帮我找抽纸"):
        print(event)

asyncio.run(main())
```

## 目录

```
src/shop_agent/
├── core/          协议、端口、运行内核、上下文、技能、插件
├── adapters/      MCP / OpenAI 兼容模型 / 本地函数工具
├── packs/ecommerce/  电商默认包（卡片、渲染、技能），可不用
├── hosts/fastapi/  HTTP 宿主：会话 CRUD + SSE + 卡片回调
└── testing.py     脚本化模型，无需 Key 即可测试
examples/          可直接运行的示例（含 web 页面）
tests/             协议快照、循环、插件、技能、HTTP、存储
```

## 存储

| spec | 说明 |
|---|---|
| `memory` | 默认，进程内 |
| `file://./data` | 每个会话一个 jsonl（state 单独一个 `.state.json`） |
| `redis://host:6379/0` | 多实例共享，key 前缀 `shop_agent:` |
| `postgres://user:pass@host/db` | 自动建 `shop_agent_sessions` / `shop_agent_messages` |
| `postgres://...\|redis://...` | PG 权威 + Redis 消息热缓存（缓存故障自动穿透） |

实现 `SessionStore` 只需 5 个方法；如果还要支持“免模型接口写状态”（结算 / 客服会话 / 浮层），
再实现 `StatefulStore` 的 `load_state / save_state`，`SessionMeta.session_type` 会自动来自 `state.session_type`。
`CachedStore` 会自动把 state 代理到权威存储，宿主不用再手工剥 `primary`。

## HTTP 宿主

两档，按需要选：

```python
# 1) demo：4 个端点，够跑通
from shop_agent.hosts.fastapi import create_app
app = create_app(agent)

# 2) 生产：租约 / 断线重连 / 停止 / 会话 CRUD / 回放 / 审批 一次给全
from shop_agent.hosts.fastapi import install_agent_api
install_agent_api(app, agent_factory, prefix="/v1", auth=require_principal)
```

`install_agent_api` 提供的端点：

```text
POST   {prefix}/chat/stream                  SSE；同会话并发 -> 409 session_busy
GET    {prefix}/sessions/{sid}/attach        断线重连（?last_id= 续点，回放 + 跟随）
POST   {prefix}/sessions/{sid}/cancel        停止当前回合（bus 打标 + 取消任务）
GET    {prefix}/sessions                     列表（含 session_type / metadata）
GET    {prefix}/sessions/{sid}               详情：state + messages + runs
PATCH  {prefix}/sessions/{sid}               重命名
DELETE {prefix}/sessions/{sid}               删除
GET    {prefix}/runs/{run_id}                回合事件回放
GET    {prefix}/approvals/{nonce}            按一次性令牌查审批
POST   {prefix}/approvals/{id}/decide        批准 / 拒绝
GET    {prefix}/healthz                      存活探针
```

语义：SSE 断开**不**取消回合（任务独立跑完，靠 attach 续看），只有显式 cancel 才停；
事件同时 publish 到 turn bus，多实例可重连。`done` 永远是最后一帧，之后补 `data: [DONE]`。

## 配置装配

宿主不必记住 14 个构造参数，用一份字典即可：

```python
from shop_agent import ShopAgent

agent = ShopAgent.from_config({
    "llm": {"provider": "deepseek", "model": "deepseek-chat", "api_key": "..."},
    "tools": [make_tenant_source("http://localhost:8000/mcp", "sk-...")],
    "store": "postgres://...|redis://localhost:6379/1",
    "pack": "ecommerce",                       # 内置领域包，等价于 plugins=[EcommercePack(...)]
    "pack_config": {"payment_secret": "...", "token_store": None, "token_ttl": 300},
    "concurrency": {"llm": 8, "tool": 16, "search": 4},   # UpstreamGate
    "turn_bus": "redis://localhost:6379/1",     # 不传则单实例 LocalTurnBus
    "protocol": "rich",
    "tool_contract": "strict",
})
await agent.setup()
```

键与构造参数一一对应，显式传 `plugins` 时忽略 `pack`；`from_config(cfg, **overrides)` 的 overrides 优先。

## 工具契约

`Pack.required_tools` 声明“没有这些工具我就不工作”（glob），`setup()` 时检查：

| `tool_contract` | 行为 |
|---|---|
| `strict` | 缺工具直接抛 `ToolContractError`，装配失败（线上推荐） |
| `warn`（默认） | 只记 error 日志，服务继续（demo / 灰度） |
| `off` | 不检查 |

典型用途：MCP 工具改名、白名单 glob 写错，不再等到模型调用时才 503 `tool_missing`。

## 状态与审批

- **状态**：pack 的 `snapshot()` 合并成会话级 `state`（购物车 / 待支付 / 地址簿），
  存 `StatefulStore`；`session_type` 也来自 `state.session_type`，侧栏分组靠它。
- **审批**：`Ports.approval`（`ApprovalPort`）让 pack 把“待确认支付/退款”落成 pending 记录，
  用户确认后再由宿主 `decide_approval`；`MemoryStore` / `SqlStore` 都已实现，`ports_for_store(store)`
  会自动按存储能力装配四个端口（trace / 账本 / run 快照 / 审批），无需宿主写胶水。

## 四个扩展点

| 想改什么 | 怎么做 | 要不要改框架 |
|---|---|---|
| 模型 / MCP / 存储 / 范式 | 改配置 | 否 |
| 重试、限流、审计、脱敏 | 写 Middleware | 否 |
| 行业能力（卡片、渲染、钩子） | 写 Pack | 否 |
| 推理策略（并行、多 agent） | 写 Paradigm | 否 |
| 事件协议语义 | — | 不建议，会破坏前端 |

## 技能

技能是纯 Markdown（`*/SKILL.md`），不需要写代码：

```markdown
---
name: search_skill
description: 搜索商品
triggers: [搜, 找商品, 多少钱]
tools: [product_search]
---
# 搜索商品
...
```

支持多目录，后者覆盖前者；启动时校验工具名是否存在。

## 协议

所有输出都是 `AgentEvent`：`text.delta` / `block` / `tool.start` / `tool.end` / `done` / `error`。
富内容装在 `Block` 里（`kind=card` 时由 Pack 声明 `card_type`），SSE / WebSocket / 函数调用共用同一结构。

## 日志

框架只在 `shop_agent.*` 命名空间下打 `logging` 日志，**不配置 handler、不调用 basicConfig**
（库不该抢宿主的日志配置）。因此：

- 宿主必须自己初始化日志，否则 INFO 会被丢弃（只有 WARNING+ 落到 lastResort）；
- logger 都是 NOTSET，会继承 root 的级别：宿主把 root 设成 `DEBUG`，
  框架的 `[tool] … args=…`、`[llm] turn=…` 等 DEBUG 日志就自动生效；
- 宿主可用 `logging.getLogger("shop_agent").setLevel(...)` 单独调框架日志级别。

宿主初始化日志的常见做法：把 root 设为 `INFO` 或 `DEBUG`，再把
`httpx/mcp/langchain` 等第三方库压到 `WARNING`，避免它们的请求日志淹没业务日志。
也可以用 `SHOP_LOG_LEVEL` 这类环境变量控制框架日志级别。

## 示例

示例提供两条干净的运行路径：**零 Key 本地跑**（脚本模型 + 本地假工具 / 离线 mock MCP），或 **接官方 MCP**（到 [WanToBuy 开发者平台](https://developers.wantobuy.com.cn/dev-login) 注册拿 Endpoint 和 Key）。

**路径 A：零 Key 本地跑**（无需任何配置，在仓库根目录执行；已 `pip install -e` 时可省略 `PYTHONPATH=./src`）：

```bash
PYTHONPATH=./src python examples/01_lite_chat.py "现在几点"
PYTHONPATH=./src python examples/02_ecommerce_cards.py        # 商品卡事件
PYTHONPATH=./src python examples/04_skills.py "去阿尔山有什么攻略"
PYTHONPATH=./src python examples/05_middleware.py             # 审计 / 限流 / 拦截支付
PYTHONPATH=./src python examples/06_storage.py                # 会话持久化（--all 探测 redis/postgres）
PYTHONPATH=./src python examples/07_custom_mcp_server.py --serve
PYTHONPATH=./src python examples/08_custom_pack.py            # 自定义 Pack + 卡片
PYTHONPATH=./src python examples/09_full_shopping.py          # 完整购物链路（路由/技能/中间件/卡片/护栏）

# 离线 mock MCP（工具名与官方一致，走真实 MCP 协议）：
PYTHONPATH=./src python examples/mock_mcp_server.py --serve   # 终端 1
SHOP_MCP_URL=http://127.0.0.1:8765/mcp SHOP_MCP_KEY=mock \
  PYTHONPATH=./src python examples/09_full_shopping.py --mcp   # 终端 2
```

**路径 B：接官方 MCP**：

```bash
cp examples/.env.example examples/.env   # 填入 SHOP_MCP_URL 和 SHOP_MCP_KEY，可选 SHOP_LLM_API_KEY
PYTHONPATH=./src python examples/00_official_mcp.py "抽纸"     # 裸 MCP，需要官方 Key
PYTHONPATH=./src python examples/03_fastapi_server.py --mcp    # 起 HTTP 服务 + 内置聊天页
PYTHONPATH=./src python examples/09_full_shopping.py --mcp     # 完整购物链路（真实 MCP）
```

`07` 需要两个终端：先 `--serve` 起服务，再跑调用端。

**模型一直不出字？** vLLM 新版把思考放在 `delta.reasoning`，`langchain-openai` 只认
`reasoning_content`，思考期间内容会被整段丢弃（看起来像卡死）。示例对 `qwen` 模型会自动
关闭思考；要强制开启可设 `SHOP_LLM_EXTRA_BODY={}`。

变量表与「每个示例看什么」见 [`examples/README.md`](examples/README.md)，
站点版说明见 [`docs/examples.md`](docs/examples.md)。

## License

MIT
