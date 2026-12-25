# 扩展点

按“想改什么”选择扩展点：

| 想改什么 | 扩展点 |
|---|---|
| 工具来源 | `ToolSource` / `MCPToolSource` / `FunctionToolSource` |
| 工具前后逻辑 | `Middleware` |
| 行业能力 | `Pack` |
| 推理策略 | `Runner` / `Paradigm` |
| 范式选择 | `Router` / `RuleRouter` |
| 存储 | `SessionStore` / `StatefulStore` |
| 模型 | `build_llm` / 直接传 ChatModel |
| 宿主 | `shop_agent.hosts.fastapi.create_app` |

## Middleware

```python
from shop_agent import Middleware

class AuditArgs(Middleware):
    async def before_tool(self, ctx, call):
        print("tool", call.name, call.args)
        return None

    async def after_tool(self, ctx, call, result):
        print("done", call.name, result.ok)

agent = ShopAgent(llm={...}, tools=tools, plugins=[AuditArgs()])
```

`before_tool` 返回 `ToolResult` 可以拦截调用；`on_error` 可以做重试或降级。

## Pack

```python
from shop_agent import Pack

class WeatherPack(Pack):
    name = "weather"
    prompt = "回答天气时先调用 weather 工具，不要编造温度。"
    required_tools = ("weather",)

    async def after_run(self, ctx, state):
        return []
```

Pack 可以贡献 prompt、skills 目录、工具白名单、卡片、动作和钩子。

## Runner

自定义 Runner 实现 `Paradigm`，在 `run()` 里消费 `RunState` 并产出事件；适合并行、多 Agent 或固定流程。优先用内置 `react` / `plan_execute`，不够再写。

## Router

继承 `RuleRouter`，先走规则，未命中再回退 LLM。`examples/09_full_shopping.py` 里有完整用法。

## Store

实现 `SessionStore` 的会话读写方法，或 `StatefulStore` 的状态方法；先用 `make_store` 的内置实现，确认不够再自定义。

## 对应示例

- `examples/05_middleware.py`：自定义中间件 + 内置 `RateLimit` / `Forbid`；
- `examples/08_custom_pack.py`：自定义 Pack（prompt + `required_tools` + 卡片）；
- `examples/07_custom_mcp_server.py`：自定义工具来源。
