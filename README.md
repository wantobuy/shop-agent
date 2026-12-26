# shop-agent

电商 Agent 框架：基于 WanToBuy MCP 接口构建的轻量 Harness 框架，具备从商品发现、研究、下单到履约的全链路能力；同时支持开发者自定义 MCP 层与业务逻辑，便于系统地构建电商能力、或将其集成至自有 Agent。PyPI 包名为 `wantobuy-shop-agent`，代码导入名为 `shop_agent`。

- **全链路电商**：覆盖商品发现、攻略研究、加购、议价、结算下单到订单履约、退款售后的完整交易链路；内置电商场景技能、商品卡 / 购物车卡协议与统一事件流，分钟级接入 WanToBuy 官方 MCP。
- **可自定义**：工具层（官方 MCP、自建 MCP、本地函数）、业务规则（Skill、Middleware、Pack）、推理策略（ReAct / Plan-Execute / 自定义 Router）与存储（memory / file / Redis / Postgres）均可插拔定制，既支持独立搭建电商 Agent，也能作为能力模块嵌入你现有的 Agent。
- **安全可靠**：内置支付护栏——模型自行调用 `pay` / `refund` 会被拦截，真实扣款必须由用户在卡片确认后由宿主系统发起；支持接口权限范围（scope）校验与错误友好降级、按 `tenant + user_ref` 隔离会话与状态，以及启动期工具契约检查（`strict` 模式下缺工具直接报错，不带病上线）。

## 安装

```bash
pip install "wantobuy-shop-agent[all]"
```

只想要最小内核（不含 MCP / Redis / FastAPI 等可选依赖）：

```bash
pip install wantobuy-shop-agent
```

## 快速接入

到 [WanToBuy 开发者平台](https://developers.wantobuy.com.cn/dev-login) 注册开发者账号，拿到 Endpoint 和 Key 后：

```python
import asyncio
from shop_agent import MCPToolSource, ShopAgent, TextDelta
from shop_agent.packs.ecommerce import EcommercePack

async def main():
    agent = ShopAgent(
        llm={"provider": "openai", "model": "gpt-4o-mini", "api_key": "你的模型 Key", "base_url": ""},
        tools=MCPToolSource(
            url="https://api.wantobuy.com.cn/mcp/",
            headers={"Authorization": "Bearer 你的官方 MCP Key"},
        ),
        protocol="rich",
        plugins=[EcommercePack()],   # 启用内置电商技能、商品卡与支付护栏
        store="memory",
    )
    async for event in agent.stream("session-1", "帮我找抽纸", user_ref="buyer-001"):
        if isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
    await agent.aclose()

asyncio.run(main())
```

框架只输出统一的 `AgentEvent`（`text.delta` / `tool.start` / `tool.end` / `block` / `done` / `error`），你可以直接通过 SSE / WebSocket 推给任何前端。

## 文档

| 主题 | 链接 |
|---|---|
| 框架接入总览（含架构图） | https://developers.wantobuy.com.cn/docs/clients/shop-agent |
| 平台快速开始（注册与拿 Key） | https://developers.wantobuy.com.cn/docs/quickstart |
| 官方 MCP 端点与鉴权 | https://developers.wantobuy.com.cn/docs/official-mcp |
| 技能与路由（SKILL.md / RuleRouter） | https://developers.wantobuy.com.cn/docs/guides/skills |
| 存储与会话（Redis / Postgres / 多租户） | https://developers.wantobuy.com.cn/docs/guides/storage |
| 扩展点（Middleware / Pack / 支付护栏） | https://developers.wantobuy.com.cn/docs/guides/extending |
| HTTP 宿主与最小前端（SSE / 断线重连） | https://developers.wantobuy.com.cn/docs/guides/web |
| 买家与身份（匿名 ref / 注册 / 权限） | https://developers.wantobuy.com.cn/docs/guides/identity |
| 全部示例说明 | https://developers.wantobuy.com.cn/docs/examples |

## 示例（克隆仓库后运行）

```bash
git clone https://github.com/wantobuy/shop-agent.git
cd shop-agent
pip install -e ".[all]"
```

提供两种零门槛体验路径：

**路径 A：零 Key 本地跑**（用脚本模型和本地假工具，或用内置离线 mock MCP Server）

```bash
python examples/01_lite_chat.py "帮我找抽纸"
python examples/02_ecommerce_cards.py        # 商品卡事件
python examples/04_skills.py "抽纸怎么选购"   # 命中选购攻略技能（对照：传“帮我找抽纸”走商品搜索）
python examples/05_middleware.py             # 审计 / 限流 / 拦截支付
python examples/06_storage.py                # 会话持久化（--all 探测 redis/postgres）
python examples/08_custom_pack.py            # 自定义 Pack + 卡片
python examples/11_langchain_integration.py # 已有 LangChain Agent 集成 ShopAgent（包成子 Agent 工具）
python examples/12_langgraph_integration.py # LangGraph 集成 ShopAgent（包成自定义 node）

# 离线 mock MCP：工具名与官方一致，走真实 MCP 协议
python examples/mock_mcp_server.py --serve   # 终端 1
SHOP_MCP_URL=http://127.0.0.1:8765/mcp SHOP_MCP_KEY=mock \
  python examples/09_full_shopping.py --mcp  # 终端 2
```

**路径 B：接官方 MCP**（复制 `examples/.env.example` 为 `examples/.env` 并填入 Key）

```bash
cp examples/.env.example examples/.env
python examples/00_official_mcp.py "抽纸"     # 裸 MCP 工具列表与调用
python examples/03_fastapi_server.py --mcp    # 起 HTTP 服务 + 内置网页聊天
python examples/09_full_shopping.py --mcp     # 完整购物链路（真实 MCP）
```

环境变量表、每个示例「看什么」与常见问题见 [Examples 详细说明](https://developers.wantobuy.com.cn/docs/examples) 或仓库内 [`examples/README.md`](https://github.com/wantobuy/shop-agent/blob/main/examples/README.md)。

## License

[MIT](https://github.com/wantobuy/shop-agent/blob/main/LICENSE)
