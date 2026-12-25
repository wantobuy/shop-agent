# 最小前端

`examples/03_fastapi_server.py` 自带一个无构建的聊天页：

```bash
PYTHONPATH=./src python examples/03_fastapi_server.py
# open http://127.0.0.1:8099
```

前端文件在 `examples/web/index.html`，只用原生 HTML + JS，不依赖 Node。

## 事件协议

SSE 返回的每一行是一个 `AgentEvent`：

| 事件 | 前端处理 |
|---|---|
| `text.delta` | 追加文字 |
| `tool.start` / `tool.end` | 展示工具调用状态 |
| `block` | 按 `card_type` 渲染商品卡/订单卡 |
| `done` | 结束本轮 |
| `error` | 展示错误 |

## 自己接前端

```python
from shop_agent.hosts.fastapi import create_app

app = create_app(agent, static_dir="web")
```

接口：

- `POST /v1/messages`：SSE 流；
- `POST /v1/actions`：卡片按钮回调；
- `GET /v1/sessions`：会话列表。

## 产品化建议

- 不要把模型 Key 或 MCP Key 放到前端；
- 前端只拿 session id 和事件；
- 断线后用 `attach` 续看同一轮；
- 卡片按钮通过 `actions` 回传，不要直接改业务状态。
