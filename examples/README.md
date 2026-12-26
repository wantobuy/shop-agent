# 示例

所有示例共用一套环境变量，提供两条干净的运行路径：

- **路径 A：零 Key 本地跑** —— 不需要任何账号，脚本模型 + 本地假工具（或离线 mock MCP）。
- **路径 B：接官方 MCP** —— 去 WanToBuy 开发者平台注册，拿自己的 Endpoint 和 API Key。

## 路径 A：零 Key 本地跑

不配置任何 Key，直接运行即可。脚本模型按预设返回，但路由、技能、工具调用、中间件、卡片、存储都是真实逻辑：

```bash
PYTHONPATH=./src python examples/01_lite_chat.py "帮我找抽纸"
PYTHONPATH=./src python examples/02_ecommerce_cards.py
PYTHONPATH=./src python examples/04_skills.py "抽纸怎么选购"
PYTHONPATH=./src python examples/05_middleware.py
PYTHONPATH=./src python examples/09_full_shopping.py          # 完整购物链路
PYTHONPATH=./src python examples/11_langchain_integration.py   # 已有 LangChain Agent 集成（子 Agent 工具）
PYTHONPATH=./src python examples/12_langgraph_integration.py  # LangGraph 集成（ShopAgent 作为自定义 node）
```

想验证「真的走 MCP 协议、但不依赖外部服务」，用自带的离线 `mock_mcp_server.py`：

```bash
# 终端 1：启动离线 MCP Server
PYTHONPATH=./src python examples/mock_mcp_server.py --serve

# 终端 2：把官方 MCP 的地址指向本地 mock（mock 不校验 Key，填非空即可）
SHOP_MCP_URL=http://127.0.0.1:8765/mcp SHOP_MCP_KEY=mock \
  PYTHONPATH=./src python examples/09_full_shopping.py --mcp
```

## 路径 B：接官方 MCP（沙箱 / 正式）

1. 打开 [WanToBuy 开发者平台](https://developers.wantobuy.com.cn/dev-login) 注册/登录。
2. 创建应用，拿到 **MCP Endpoint**（以 `/mcp/` 结尾）和 **API Key**。
3. 写入环境变量（写进 `examples/.env` 或直接在 shell 里 export）：

```bash
export SHOP_MCP_URL="https://api.wantobuy.com.cn/mcp/"   # 或你的单店 Endpoint
export SHOP_MCP_KEY="sk_xxx"                              # 你的 API Key

# 可选：想让 Agent 用真实大模型而不是脚本模型
export SHOP_LLM_API_KEY="你的模型 Key"
export SHOP_LLM_MODEL="gpt-4o-mini"
# export SHOP_LLM_BASE_URL="https://your-openai-compatible-gateway/v1"
```

然后运行接 MCP 的示例：

```bash
PYTHONPATH=./src python examples/00_official_mcp.py --list      # 只看工具列表
PYTHONPATH=./src python examples/00_official_mcp.py "抽纸"       # 裸 MCP 搜索
PYTHONPATH=./src python examples/02_ecommerce_cards.py           # 商品卡片（配了 MCP Key 自动接真实 MCP）
PYTHONPATH=./src python examples/03_fastapi_server.py --mcp      # HTTP 服务，http://127.0.0.1:8099
PYTHONPATH=./src python examples/09_full_shopping.py --mcp       # 完整购物链路
```

> 配置加载规则：`examples/.env` 与仓库根目录 `.env` 都会被读取，**已存在的环境变量优先**（`setdefault`）。如果 shell 里残留了旧的 `export SHOP_MCP_URL`，先 `unset SHOP_MCP_URL SHOP_MCP_KEY` 再跑。

## 环境变量一览

| 变量 | 作用 | 不填时 |
|---|---|---|
| `SHOP_LLM_API_KEY` | 模型 Key | 用脚本模型 |
| `SHOP_LLM_MODEL` / `SHOP_LLM_BASE_URL` / `SHOP_LLM_PROVIDER` | 模型名 / OpenAI 兼容网关 / 厂商 | `gpt-4o-mini` |
| `SHOP_LLM_MAX_TOKENS` | 输出 token 上限 | 模型默认 |
| `SHOP_LLM_EXTRA_BODY` | 透传给模型的额外请求体（JSON） | 见下方 thinking 说明 |
| `SHOP_MCP_URL` + `SHOP_MCP_KEY` | 官方 MCP Endpoint（带 `/mcp/`）与 Key | 用本地假工具 |
| `SHOP_MCP_SELLER_SLUG` | 本地调试显式指定店铺 slug | 从 Endpoint Host 解析 |
| `SHOP_HARNESS_STORE` | `memory` / `file://` / `redis://` / `postgres://` | 各示例默认值 |

> **模型一直不出字？** 部分自建推理服务（如新版 vLLM）把思考内容放在 `delta.reasoning` 字段，
> 而 `langchain-openai` 默认只读取 `reasoning_content`，导致思考阶段看起来像卡住。示例对名称含
> `qwen` 的模型会自动关闭 thinking；要强制开启可设 `SHOP_LLM_EXTRA_BODY={}`。

## 示例清单

| 文件 | 内容 | 依赖 |
|---|---|---|
| `00_official_mcp.py` | 裸 MCP：握手、`tools/list`、`tools/call`（`--list` 只看工具） | 路径 B（无 Key 可看工具快照） |
| `01_lite_chat.py` | 最小 Agent + 本地商品搜索工具 + 事件流 | 无 |
| `02_ecommerce_cards.py` | MCP 工具 + 商品卡片（默认假数据，配了 MCP 环境变量自动接真实 MCP） | 无 |
| `03_fastapi_server.py` | FastAPI + SSE + 自带聊天页（`--mcp` 接真实 MCP） | `.[server]` |
| `04_skills.py` | 一个 `SKILL.md` 决定工具范围与输出 | 无 |
| `05_middleware.py` | 审计、限流、拦截支付/退款 | 无 |
| `06_storage.py` | 会话持久化 + Redis/Postgres 探测（`--all` / `--redis` / `--postgres`） | 可选 `.[redis]` / `.[postgres]` |
| `07_custom_mcp_server.py` | 用 `MCPServer` 暴露自己的工具，再接回来（需两个终端） | `.[mcp]` |
| `08_custom_pack.py` | 自定义 Pack：prompt + 必需工具 + 卡片 | 无 |
| `09_full_shopping.py` | 完整链路：路由 + 技能 + 中间件 + 闸门 + 卡片 + 支付护栏（`--mcp` 接真实 MCP） | 无 |
| `mock_mcp_server.py` | 离线 mock MCP Server，工具名与官方一致 | `.[mcp]` |
| `11_langchain_integration.py` | 已有 LangChain Agent 通过 `shop_expert` 子 Agent 工具集成 ShopAgent | `.[all]` |
| `12_langgraph_integration.py` | LangGraph `StateGraph`：意图路由 + 生活助手 node + `shop_node`（ShopAgent 包成自定义 node） | `.[all]` |
| `10_buyer_auth.py` | 进阶参考：终端买家注册（匿名 → 手机号 → 迁移购物车）。额外依赖业务后端的买家认证 HTTP 接口（`/api/agents/resolve`、`/api/v1/buyer/*`），通过 `A2A_BASE_URL` 指定 | `.[mcp]` + 兼容后端 |

## 常用命令速查

```bash
PYTHONPATH=./src python tests/test_examples_smoke.py        # 一键离线跑全部示例（冒烟）
PYTHONPATH=./src python tests/test_examples_smoke.py 11 12  # 只跑指定编号
pytest tests/test_examples_smoke.py                          # 或交给 pytest 跑

PYTHONPATH=./src python examples/06_storage.py                      # 文件存储，连跑两次看历史累积
PYTHONPATH=./src python examples/06_storage.py --all                # 探测 memory/file/redis/postgres
PYTHONPATH=./src python examples/06_storage.py --redis              # REDIS_URL=... 用 Redis 跑
PYTHONPATH=./src python examples/06_storage.py --postgres           # SHOP_DATABASE_URL=... 用 PG 跑

PYTHONPATH=./src python examples/07_custom_mcp_server.py --serve    # 终端 1
PYTHONPATH=./src python examples/07_custom_mcp_server.py            # 终端 2
```

## 各示例看什么

- `00`：MCP 的本质是几个标准请求（初始化、通知、列工具、调工具），先看懂协议再接框架。
- `01`：`ShopAgent` 最少需要什么；`TextDelta` / `ToolEnd` 就是前端要消费的事件。
- `02`：同一份工具，加 `EcommercePack` 就有了商品卡片。
- `03`：`create_app` 一条命令起 HTTP 服务，`POST /v1/messages` 走 SSE。
- `04`：技能是 Markdown；命中后 `session.started.skill` 会带技能名。
- `05`：中间件在工具切点上生效，拦截结果以 `guardrail` 返回给模型。
- `06`：`make_store(spec)` 一个字符串切存储；连不上 Redis/PG 时打印连接串与启动提示。
- `07`：自定义工具不必改框架，暴露成 MCP 后与官方 MCP 用法完全一致。
- `08`：行业能力打包成 Pack，换业务只换 Pack。
- `09`：一条链路看全所有机制——router 命中 intent / 技能切换 / 中间件耗时 / 商品卡与购物车卡 / state 快照 / pay 被 Forbid 拦成 guardrail。
- `10`：买家身份演示——匿名 `agent_user_ref` 默认只有只读权限，注册后获得购物车/下单权限，并通过 `merge-anonymous` 迁移匿名数据。
- `mock_mcp_server`：无真实 Key 时替代官方端点，也是自定义 MCP 接入的最小模板。

更多说明见 [`docs/`](../docs/)。
