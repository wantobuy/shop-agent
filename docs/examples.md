# 示例

仓库 `examples/` 下有一组可运行示例，覆盖从「裸 MCP」到「完整购物链路」。提供两条干净的运行路径：

- **路径 A：零 Key 本地跑** —— 不需要任何账号，脚本模型 + 本地假工具（或离线 mock MCP）。
- **路径 B：接官方 MCP** —— 到 WanToBuy 开发者平台注册，拿自己的 Endpoint 和 API Key。

## 路径 A：零 Key 本地跑

不配置任何 Key 直接运行即可。脚本模型按预设返回，但路由、技能、工具调用、中间件、卡片、存储都是真实逻辑：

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

# 终端 2：把 MCP 地址指向本地 mock（mock 不校验 Key，填非空即可）
SHOP_MCP_URL=http://127.0.0.1:8765/mcp SHOP_MCP_KEY=mock \
  PYTHONPATH=./src python examples/09_full_shopping.py --mcp
```

## 路径 B：接官方 MCP

1. 打开 [WanToBuy 开发者平台](https://developers.wantobuy.com.cn/dev-login) 注册/登录。
2. 创建应用，拿到 **MCP Endpoint**（以 `/mcp/` 结尾）和 **API Key**。
3. 复制配置模板并填写：

    ```bash
    cp examples/.env.example examples/.env
    # 填入 SHOP_MCP_URL 和 SHOP_MCP_KEY；可选填 SHOP_LLM_API_KEY 用真实模型
    ```

配置加载规则：`examples/.env` 和仓库根目录 `.env` 都会被读取，**已存在的环境变量优先**。如果 shell 里残留旧的 `export SHOP_MCP_URL`，先 `unset SHOP_MCP_URL SHOP_MCP_KEY` 再跑。

填好后运行：

```bash
PYTHONPATH=./src python examples/00_official_mcp.py --list      # 只看工具列表
PYTHONPATH=./src python examples/00_official_mcp.py "抽纸"       # 裸 MCP 搜索
PYTHONPATH=./src python examples/02_ecommerce_cards.py "抽纸"    # 商品卡片（自动识别 MCP 配置）
PYTHONPATH=./src python examples/03_fastapi_server.py --mcp      # HTTP 服务，http://127.0.0.1:8099
PYTHONPATH=./src python examples/09_full_shopping.py --mcp       # 完整购物链路
```

### 环境变量一览

| 变量 | 作用 | 不填时 |
|---|---|---|
| `SHOP_LLM_API_KEY` | 模型 Key | 用脚本模型 |
| `SHOP_LLM_MODEL` / `SHOP_LLM_BASE_URL` / `SHOP_LLM_PROVIDER` | 模型名 / OpenAI 兼容网关 / 厂商 | `gpt-4o-mini` |
| `SHOP_LLM_MAX_TOKENS` | 输出上限 | 模型默认 |
| `SHOP_LLM_EXTRA_BODY` | 透传给 OpenAI 兼容服务的额外请求体（JSON） | 见下方说明 |
| `SHOP_MCP_URL` + `SHOP_MCP_KEY` | 官方 MCP（URL 带 `/mcp/`） | 用本地假工具 |
| `SHOP_MCP_SELLER_SLUG` | 本地调试显式指定店铺 slug | 从 Endpoint Host 解析 |
| `SHOP_HARNESS_STORE` | `memory` / `file://` / `redis://` / `postgres://` | 各示例自己的默认值 |

!!! warning "模型一直不出字？"
    部分自建推理服务（如新版 vLLM）把思考放在 `delta.reasoning` 字段，而 `langchain-openai`
    默认只认 `reasoning_content`，思考期间看起来像卡住。示例对名称含 `qwen` 的模型会自动关闭
    thinking；要强制开启可设 `SHOP_LLM_EXTRA_BODY={}`。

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
| `07_custom_mcp_server.py` | 用 `MCPServer` 暴露自己的工具，再接回来（两个终端） | `.[mcp]` |
| `08_custom_pack.py` | 自定义 Pack：prompt + 必需工具 + 卡片 | 无 |
| `09_full_shopping.py` | 完整购物链路：路由 + 技能 + 中间件 + 闸门 + 卡片 + 支付护栏 | 无（`--mcp` 接真实 MCP） |
| `mock_mcp_server.py` | 离线 mock MCP Server，工具名与官方一致 | `.[mcp]` |
| `11_langchain_integration.py` | 已有 LangChain Agent 通过 `shop_expert` 子 Agent 工具集成 ShopAgent | `.[all]` |
| `12_langgraph_integration.py` | LangGraph `StateGraph`：意图路由 + 生活助手 node + `shop_node`（ShopAgent 包成自定义 node） | `.[all]` |
| `10_buyer_auth.py` | 进阶参考：终端买家注册（匿名 → 手机号 → 迁移购物车），需业务后端提供买家认证接口（`/api/agents/resolve`、`/api/v1/buyer/*`），通过 `A2A_BASE_URL` 指定 | `.[mcp]` + 兼容后端 |

## 常用命令速查

在仓库根目录执行；`PYTHONPATH=./src` 让你不装包也能跑（已 `pip install -e` 时可省略）。

```bash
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
- `11`：把 `ShopAgent` 包成 LangChain `@tool`（`shop_expert`），让已有的 `create_agent` 在保留原有工具的同时获得电商能力；买家身份用 `contextvars` 注入，卡片事件旁路交给前端。
- `12`：把 `ShopAgent` 包成 LangGraph 自定义 node（`shop_node`），配合意图路由 + 普通聊天 node 组成 `StateGraph`；意图存进 state 走条件边而不进消息历史，卡片事件旁路交给前端。
- `mock_mcp_server`：没有真实 Key 时替代官方端点，也是自定义 MCP 接入的最小模板。

## 09 的三轮输出

以 `09_full_shopping.py` 为例，能看到这些事件依次出现：

```text
>>> 帮我找抽纸
    route: intent=search risk=R0        ← RuleRouter
    session: skill=search_skill         ← 技能命中，工具收窄
    [tool] product_search ok
    [card] product × 2                  ← EcommercePack 渲染
    [state] {"cart_items": []}

>>> 把第一个加入购物车
    [tool] cart_add ok
    [card] cart
    [state] {"cart_items": [{...}]}     ← 会话状态累积

>>> 支付批次 batch_id=1001，直接付款
    route: intent=checkout risk=R1
    [tool] pay blocked(支付/退款需要用户在支付卡上确认后由系统发起…)
```

`[mw]` 行来自示例里的 `Timing` 中间件；`pay blocked` 是 Pack 的 `Forbid` 提前拦截，
说明策略在工具执行前生效。
