# shop-agent 文档

> 完整文档统一维护在官网：[https://developers.wantobuy.com.cn/docs/clients/shop-agent](https://developers.wantobuy.com.cn/docs/clients/shop-agent)（技能、存储、扩展点、HTTP 宿主、买家身份均在官网对应指南页）。本目录保留仓库内离线参考副本，以官网为准。

`shop-agent` 是一个电商 Agent 框架：MCP 工具、Skill、可插拔存储、卡片协议和 SSE 宿主。

## 先看这里

- [快速开始](quickstart.md)：安装、无 Key 跑通第一个 Agent
- [示例](examples.md)：10 个可运行示例，从裸 MCP 到完整购物链路
- [MCP 接入](mcp.md)：官方 MCP / 自定义 MCP
- [Skill](skills.md)：新增一个场景技能
- [存储](storage.md)：memory / file / Redis / Postgres
- [扩展点](extending.md)：Pack、Middleware、Runner、Store
- [最小前端](web.md)：无构建的 SSE 聊天页

## 示例

```bash
cp examples/.env.example examples/.env
PYTHONPATH=./src python examples/01_lite_chat.py "帮我找抽纸"
```

10 个示例的清单、运行方式和「每个示例看什么」见 [示例](examples.md)，
不填任何 Key 也能跑（脚本模型 + 本地假数据）。

## 本地预览文档

```bash
pip install mkdocs-material
mkdocs serve
```

## 官方 MCP

如果你要接 WanToBuy 官方 MCP，先看
[开发者文档](https://developers.wantobuy.com.cn/docs/quickstart)（注册、Key、Endpoint）。
本目录只讲框架本身，不重复平台接入文档。
