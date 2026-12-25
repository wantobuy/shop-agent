# MCP 接入

`MCPToolSource` 把任意 HTTP / streamable MCP Server 转成 `ToolSet`。

## 官方 MCP

```python
from shop_agent import MCPToolSource, ShopAgent

agent = ShopAgent(
    llm={...},
    tools=MCPToolSource(
        url="https://api.wantobuy.com.cn/mcp/",
        headers={"Authorization": "Bearer sk_xxx"},
    ),
)
```

平台接入（注册、Key、Endpoint）见
[WanToBuy 开发者文档](https://developers.wantobuy.com.cn/docs/quickstart)。

## 自定义 MCP

```python
from shop_agent import MCPServerSpec, MCPToolSource

tools = MCPToolSource(
    MCPServerSpec(
        url="http://127.0.0.1:8000/mcp",
        headers={"Authorization": "Bearer internal-token"},
        include=["product_*"],
        prefix="internal_",
    )
)
```

- `include` / `exclude`：按 glob 过滤工具；
- `prefix`：多 server 时避免重名；
- `headers`：可以是 dict，也可以是 `fn(ctx) -> dict`，用于按租户注入 Key。

## 多 MCP

```python
tools = [
    MCPToolSource(
        url="https://api.wantobuy.com.cn/mcp/",
        headers={"Authorization": "Bearer sk_xxx"},
        prefix="wtb_",
    ),
    MCPToolSource(
        url="http://127.0.0.1:8000/mcp",
        headers=lambda ctx: {"Authorization": f"Bearer {ctx.headers['x-internal-key']}"},
        prefix="internal_",
    ),
]
```

## 工具契约

自定义 MCP 工具建议：

- 参数用 JSON Schema，`additionalProperties: false`；
- 只有真正接受 `agent_user_ref` 的工具才声明它；
- 业务错误返回结构化 JSON：

```json
{"error": "not_found", "message": "资源不存在", "retryable": false}
```

`ToolPipeline` 会把带 `error` 的结果标记为失败，避免模型把错误当成功继续重试。

## 注意

当前工具清单在 `ShopAgent.setup()` 时拉取一次。MCP 工具**新增/删除/改参数**后需要重启 Agent；工具实现变化不需要重启。自动刷新尚未内置。

## 对应示例

- `examples/00_official_mcp.py`：不用框架，直接握手 + `tools/list` + `tools/call`；
- `examples/02_ecommerce_cards.py`：`MCPToolSource` + 商品卡；
- `examples/07_custom_mcp_server.py`：自己起一个 MCP Server 再接回来。
