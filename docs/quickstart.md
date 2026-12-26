# 快速开始

## 安装

```bash
cd shop_agent
pip install -e ".[openai,mcp]"
```

- `openai`：OpenAI 兼容模型；
- `mcp`：连接 MCP Server；
- 需要 Redis / Postgres 时再加 `.[redis]` / `.[postgres]`。

## 配置环境变量

```bash
cp examples/.env.example examples/.env
```

示例统一从环境变量读配置（见 `examples/_env.py`），同一份 `.env` 可被所有示例复用：

| 变量 | 作用 | 不填时 |
|---|---|---|
| `SHOP_LLM_API_KEY` / `SHOP_LLM_MODEL` / `SHOP_LLM_BASE_URL` | 模型与兼容网关 | 用脚本模型，固定回复 |
| `SHOP_MCP_URL` / `SHOP_MCP_KEY` | 官方 MCP Endpoint（带 `/mcp/`）与 Key | 用本地假工具 |
| `SHOP_HARNESS_STORE` | 存储介质（见[存储](storage.md)） | 各示例自己的默认值 |

`examples/.env` 与仓库根目录的 `.env` 都会被读取，已存在的环境变量优先。

## 无 Key 跑通

```bash
PYTHONPATH=./src python examples/01_lite_chat.py "帮我找抽纸"
```

（已 `pip install -e` 时可省略 `PYTHONPATH=./src`。）

这个示例使用 `shop_agent.testing.scripted` 脚本模型，不需要 API Key，能直接看到本地 `product_search` 工具被调用以及文字输出：

- `tool.end`
- `text.delta`

## 接真实模型

```python
import asyncio

from shop_agent import FunctionToolSource, ShopAgent, TextDelta, tool

@tool(name="product_search", description="按关键词搜索商品")
def product_search(args):
    return {"products": [{"title": "心相印抽纸 24 包", "price_yuan": "39.90"}], "total": 1}

async def main():
    agent = ShopAgent(
        llm={
            "provider": "openai-compatible",
            "model": "gpt-4o-mini",
            "api_key": "sk-xxx",
            "base_url": None,
        },
        tools=FunctionToolSource(product_search),
        store="memory",
        plan="react",
    )

    async for event in agent.stream("demo", "帮我找抽纸"):
        if isinstance(event, TextDelta):
            print(event.text, end="")

asyncio.run(main())
```

## 下一步

- 示例清单与运行方式：[示例](examples.md)
- 接 MCP：[MCP 接入](mcp.md)
- 加场景技能：[Skill](skills.md)
- 换存储：[存储](storage.md)
- 写扩展：[扩展点](extending.md)
