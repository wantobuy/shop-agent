"""HTTP 宿主示例：一条命令起服务，自带聊天页。

    PYTHONPATH=./src python examples/03_fastapi_server.py            # 本地假工具
    PYTHONPATH=./src python examples/03_fastapi_server.py --mcp       # 接官方真实 MCP

    http://127.0.0.1:8099

接口：
    POST /v1/messages   SSE 流（text.delta / block / tool.* / done）
    POST /v1/actions    卡片按钮回调，复用同一条链路
    GET  /v1/sessions   会话列表
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import uvicorn
from _env import describe, llm_config, load_env, mcp_spec, store_spec

from shop_agent import FunctionToolSource, MCPToolSource, ShopAgent, tool
from shop_agent.hosts.fastapi import create_app
from shop_agent.packs.ecommerce import EcommercePack

MOCK_PRODUCTS = [
    {
        "sku_id": 54457,
        "product_id": 57465,
        "seller_id": 1001,
        "title": "心相印 抽纸 3 层 120 抽 24 包 整箱装",
        "price_yuan": "39.90",
        "original_price_yuan": "59.90",
        "shop_name": "demo-shop",
        "purchase_mode": "direct",
    },
    {
        "sku_id": 23274,
        "title": "洁柔 抽纸 4 层 90 抽 20 包",
        "price_yuan": "29.90",
        "shop_name": "taobao-market",
        "purchase_mode": "redirect",
        "buy_url": "https://item.taobao.com/item.htm?id=000000",
        "buy_platform": "taobao",
    },
]


@tool(name="product_search", description="按关键词搜索商品")
def product_search(args):
    return {"products": MOCK_PRODUCTS, "total": len(MOCK_PRODUCTS)}


@tool(name="cart_add", description="把商品加入购物车")
def cart_add(args):
    return {"ok": True, "cart_id": 1, "sku_id": args.get("sku_id"), "quantity": args.get("quantity", 1)}


def build_llm():
    llm = llm_config()
    if llm is not None:
        return llm
    from shop_agent.testing import ai_text, ai_tool, scripted

    return scripted(
        ai_tool("product_search", {"query": "抽纸"}),
        ai_text("为你找到 2 个商品：心相印抽纸可直接加购；洁柔抽纸需在淘宝下单。"),
    )


def build_tools():
    """--mcp 时接真实 MCP（需 SHOP_MCP_URL/KEY），否则用本地假工具。"""
    if "--mcp" in sys.argv:
        spec = mcp_spec()
        if spec is None:
            print("未配置 SHOP_MCP_URL/KEY，回退本地假工具")
        else:
            return MCPToolSource(spec)
    return FunctionToolSource(product_search, cart_add)


def build_agent() -> ShopAgent:
    return ShopAgent(
        llm=build_llm(),
        tools=build_tools(),
        store=store_spec(),
        plan="react",
        protocol="rich",
        plugins=[EcommercePack()],
    )


if __name__ == "__main__":
    load_env()
    agent = build_agent()
    print(describe())
    web_dir = Path(__file__).parent / "web"
    app = create_app(agent, static_dir=web_dir)
    port = int(os.getenv("PORT", "8099"))
    print(f"open http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
