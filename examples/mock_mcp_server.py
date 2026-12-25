"""离线 mock MCP Server：用 FastMCP 实现与官方同名的工具，零依赖、零网络。

用途：
  - 没有 SHOP_MCP_KEY 时也能跑通「接 MCP」的完整链路（与 examples/09 --mcp 行为一致）
  - 单测 / CI 里替代真实 MCP
  - 演示 ShopAgent 如何把任意 MCP Server（不一定是 Wantobuy）接进来

启动（终端 1）：
    PYTHONPATH=./src python examples/mock_mcp_server.py --serve
    # → http://127.0.0.1:8765/mcp/

客户端（终端 2）：把 examples/.env 里的 SHOP_MCP_URL 指向本地：
    export SHOP_MCP_URL=http://127.0.0.1:8765/mcp/
    export SHOP_MCP_KEY=mock
    PYTHONPATH=./src python examples/09_full_shopping.py --mcp

实现的工具（与官方同名，参数尽量贴近）：
  product_search / product_detail / cart_add / cart_view / cart_update / cart_clear
  orders / order_view
  pay（直接返回假支付链接，不走真实通道）

不带 Authorization 校验 —— 这是本地 mock，key 随便填。
"""
from __future__ import annotations

import os
import sys
import time

PORT = int(os.getenv("MOCK_MCP_PORT", "8765"))

# ---------- 内存数据 ----------
PRODUCTS = [
    {
        "sku_id": 54457,
        "product_id": 57465,
        "seller_id": 1001,
        "title": "心相印 抽纸 3 层 120 抽 24 包 整箱装",
        "price_yuan": "39.90",
        "original_price_yuan": "59.90",
        "shop_name": "demo-shop",
        "purchase_mode": "direct",
        "images": ["https://example.com/p1.jpg"],
    },
    {
        "sku_id": 23274,
        "product_id": 57466,
        "seller_id": 1002,
        "title": "洁柔 抽纸 4 层 90 抽 20 包",
        "price_yuan": "29.90",
        "original_price_yuan": "39.90",
        "shop_name": "demo-shop",
        "purchase_mode": "direct",
        "images": ["https://example.com/p2.jpg"],
    },
]

CARTS: dict[str, list[dict]] = {}       # user_ref -> items
ORDERS: dict[str, list[dict]] = {}      # user_ref -> orders
PAY_BATCHES: dict[int, dict] = {}       # batch_id -> batch


def _user(arguments: dict) -> str:
    return str(arguments.get("agent_user_ref") or "anonymous")


def serve() -> None:
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        raise SystemExit('缺少 mcp 2.x 依赖：pip install -e ".[mcp]"') from None

    server = MCPServer("mock-wantobuy")

    @server.tool()
    def product_search(query: str, agent_user_ref: str = "anonymous") -> dict:
        """按关键词搜索商品（mock：返回全部演示商品）。"""
        q = query.strip()
        hits = [p for p in PRODUCTS if q.lower() in p["title"].lower()] or PRODUCTS
        return {"products": hits, "total": len(hits), "query": q}

    @server.tool()
    def product_detail(sku_id: int, agent_user_ref: str = "anonymous") -> dict:
        """查看单个 SKU 详情。"""
        for p in PRODUCTS:
            if p["sku_id"] == int(sku_id):
                return {**p, "stock": 100}
        return {"error": "not_found", "sku_id": int(sku_id)}

    @server.tool()
    def cart_add(sku_id: int, quantity: int = 1, agent_user_ref: str = "anonymous") -> dict:
        """把 SKU 加入购物车。"""
        user = _user({"agent_user_ref": agent_user_ref})
        item = next((p for p in PRODUCTS if p["sku_id"] == int(sku_id)), None)
        if item is None:
            return {"error": "sku_not_found", "sku_id": int(sku_id)}
        cart = CARTS.setdefault(user, [])
        cart.append({"sku_id": item["sku_id"], "title": item["title"], "quantity": int(quantity),
                     "price_yuan": item["price_yuan"]})
        total = sum(float(i["price_yuan"]) * i["quantity"] for i in cart)
        return {"ok": True, "cart": {"items": cart, "total_yuan": f"{total:.2f}"}}

    @server.tool()
    def cart_view(agent_user_ref: str = "anonymous") -> dict:
        """查看购物车。"""
        user = _user({"agent_user_ref": agent_user_ref})
        cart = CARTS.get(user, [])
        total = sum(float(i["price_yuan"]) * i["quantity"] for i in cart)
        return {"cart": {"items": cart, "total_yuan": f"{total:.2f}"}}

    @server.tool()
    def cart_clear(agent_user_ref: str = "anonymous") -> dict:
        """清空购物车。"""
        user = _user({"agent_user_ref": agent_user_ref})
        CARTS[user] = []
        return {"ok": True}

    @server.tool()
    def orders(agent_user_ref: str = "anonymous") -> dict:
        """列订单。"""
        user = _user({"agent_user_ref": agent_user_ref})
        return {"orders": ORDERS.get(user, [])}

    @server.tool()
    def pay(batch_id: int, agent_user_ref: str = "anonymous") -> dict:
        """mock 支付：直接返回假支付链接，不调真实通道。"""
        batch = PAY_BATCHES.get(int(batch_id))
        if batch is None:
            PAY_BATCHES[int(batch_id)] = {"status": "paid", "paid_at": time.time()}
        return {"ok": True, "pay_url": f"https://example.invalid/pay/{batch_id}", "batch_id": int(batch_id)}

    print(f"mock MCP 已启动：http://127.0.0.1:{PORT}/mcp/ （Ctrl+C 退出）")
    print("可用工具：product_search / product_detail / cart_add / cart_view / cart_clear / orders / pay")
    server.run(transport="streamable-http", host="127.0.0.1", port=PORT)


if __name__ == "__main__":
    if "--serve" in sys.argv:
        serve()
    else:
        print(__doc__)
        sys.exit(0)
