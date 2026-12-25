"""07 · 自定义 MCP Server：把自己的工具挂上去，再用 ShopAgent 接回来。

需要 MCP 依赖：pip install -e ".[mcp]"（或 pip install "shop-agent[mcp]"）。

终端 1（起服务）：
    PYTHONPATH=./src python examples/07_custom_mcp_server.py --serve

终端 2（当客户端）：
    PYTHONPATH=./src python examples/07_custom_mcp_server.py

客户端用的是和官方 MCP 完全一样的 MCPToolSource，只是 URL 换成本地；
真实项目里把库存查询接到自己的 ERP/数据库即可。
"""
from __future__ import annotations

import asyncio
import os
import sys

MCP_URL = os.getenv("MCP_URL", "http://127.0.0.1:8765/mcp")
INVENTORY = {54457: 12, 23274: 0}


def serve() -> None:
    try:
        # mcp 2.x：FastMCP 已更名为 MCPServer
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        raise SystemExit('缺少 mcp 2.x 依赖：pip install -e ".[mcp]"') from None

    server = MCPServer("inventory")

    @server.tool()
    def stock(sku_id: int) -> dict:
        """查询某个 SKU 的可售库存。"""
        available = INVENTORY.get(int(sku_id))
        return {
            "sku_id": int(sku_id),
            "available": available,
            "in_stock": bool(available),
        }

    print(f"inventory MCP 已启动：{MCP_URL}（Ctrl+C 退出）")
    server.run(transport="streamable-http", host="127.0.0.1", port=8765)


async def client() -> None:
    from _env import ThinkingPrinter, describe, llm_config, load_env

    from shop_agent import (
        ErrorEvent,
        MCPServerSpec,
        MCPToolSource,
        ShopAgent,
        TextDelta,
        Thinking,
        ToolEnd,
    )

    load_env()
    tools = MCPToolSource(MCPServerSpec(url=MCP_URL, timeout_s=10))

    llm = llm_config()
    if llm is None:
        from shop_agent.testing import ai_text, ai_tool, scripted

        llm = scripted(
            ai_tool("stock", {"sku_id": 54457}),
            ai_text("54457 还有 12 件，可以直接卖。"),
        )

    agent = ShopAgent(llm=llm, tools=tools, store="memory", plan="react")
    print(describe())
    thinking = ThinkingPrinter()
    try:
        async for event in agent.stream("demo-custom-mcp", "54457 还有货吗"):
            if isinstance(event, Thinking):
                thinking()
            elif isinstance(event, ToolEnd):
                print(f"[tool] {event.name} ok={event.ok} {event.preview[:120]}")
            elif isinstance(event, TextDelta):
                print(event.text, end="", flush=True)
            elif isinstance(event, ErrorEvent):
                print(f"[error] {event.code}: {event.message}")
        print()
    finally:
        # 脚本结束主动关 MCP 连接池，避免解释器退出时的 anyio 清理噪音
        await tools.aclose()


if __name__ == "__main__":
    if "--serve" in sys.argv:
        serve()
    else:
        asyncio.run(client())
