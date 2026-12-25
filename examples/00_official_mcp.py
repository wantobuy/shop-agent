"""00 · 不写框架，直接调官方 MCP（只看协议本身）。

    PYTHONPATH=./src python examples/00_official_mcp.py --list          # 只看工具列表（无 Key 也可以）
    cp examples/.env.example examples/.env                             # 填 SHOP_MCP_KEY
    PYTHONPATH=./src python examples/00_official_mcp.py "抽纸"          # 实时 tools/list + tools/call

流程：initialize -> notifications/initialized -> tools/list -> tools/call。
依赖只有 httpx（shop_agent 已带），不需要模型、不需要装 shop_agent。
没有 Key 时展示官方工具清单快照，并给出注册地址。
"""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import urlparse

import httpx
from _env import load_env

# 官方 MCP 目前按这个版本握手；服务端返回自己的版本号，以返回值为准
PROTOCOL_VERSION = "2025-06-18"
REGISTER_URL = "https://developers.wantobuy.com.cn/dev-login"

# 官方工具清单快照（2026-12 实测 34 个）：无 Key、或网络/鉴权失败时展示，
# 以实时 tools/list 为准
OFFICIAL_TOOL_GROUPS = [
    ("商品发现", ["product_search", "product_lookup", "product_detail", "guide_search", "price_preview"]),
    (
        "购物车 / 选品台",
        ["cart_add", "cart_view", "cart_update", "cart_clear", "research_add", "research_list", "research_remove", "research_clear"],
    ),
    (
        "交易 / 议价",
        ["negotiate", "negotiate_auto", "accept_offer", "negotiation_status", "negotiation_history", "pay", "payment_status"],
    ),
    (
        "订单 / 售后",
        ["checkout", "orders", "order_view", "order_status", "order_update", "refund", "refund_status", "ship_return", "shipment_status"],
    ),
    ("客服 / 辅助", ["support_ticket", "support_status", "support_send", "support_list", "taobao_price_reference"]),
]


class MCPError(RuntimeError):
    """连接、鉴权或 JSON-RPC 失败；由 main 统一兜底。"""


class MCPClient:
    """极简 streamable-HTTP MCP 客户端：够跑通握手、列工具、调工具。"""

    def __init__(self, url: str, token: str, timeout: float = 30.0) -> None:
        self.url = url
        self.token = token
        self.http = httpx.Client(timeout=timeout, follow_redirects=True)
        self.session_id: str | None = None
        self._next_id = 0

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _post(self, payload: dict) -> dict | None:
        resp = self.http.post(self.url, json=payload, headers=self._headers())
        if resp.status_code == 401:
            raise MCPError(f"401：Key 无效或没有该 Endpoint 的权限，检查 SHOP_MCP_KEY（{REGISTER_URL}）")
        resp.raise_for_status()
        # 会话 id 由服务端在 initialize 响应头里下发，后续请求都要带回去
        self.session_id = resp.headers.get("mcp-session-id") or self.session_id
        if not resp.content:
            return None
        if "text/event-stream" not in resp.headers.get("content-type", ""):
            return resp.json()
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        return None

    def _request(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        payload: dict = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            payload["params"] = params
        data = self._post(payload)
        if not data:
            raise MCPError(f"{method} 没有返回内容")
        if "error" in data:
            raise MCPError(f"{method} 失败: {data['error']}")
        return data.get("result") or {}

    def initialize(self, name: str = "shop-agent-example") -> dict:
        result = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": name, "version": "0.1.0"},
            },
        )
        # 通知没有 id，也不该有响应体
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return result

    def list_tools(self) -> list[dict]:
        return self._request("tools/list").get("tools") or []

    def call_tool(self, name: str, arguments: dict) -> dict:
        return self._request("tools/call", {"name": name, "arguments": arguments})


def endpoint(url: str) -> str:
    """和 MCPToolSource 一致：只给根地址（http://host:8000）时自动补 /mcp/。"""
    parsed = urlparse(url)
    return url.rstrip("/") + "/mcp/" if parsed.path in ("", "/") else url


def show_official_tools() -> None:
    """展示官方工具清单快照（不联网，无 Key 也能看）。"""
    print("官方 MCP 工具清单（本地快照，以实时 tools/list 为准）：")
    total = 0
    for group, tools in OFFICIAL_TOOL_GROUPS:
        total += len(tools)
        print(f"  {group}（{len(tools)}）：{', '.join(tools)}")
    print(f"  共 {total} 个")


def no_key() -> None:
    print(f"未配置 SHOP_MCP_KEY，先注册拿 Key：{REGISTER_URL}\n")
    show_official_tools()
    print(
        "\n拿到 Key 后：cp examples/.env.example examples/.env 并填入 SHOP_MCP_KEY，\n"
        "重跑本脚本即可拉取实时工具列表；加 --list 只看工具，不做 tools/call。"
    )


def main() -> None:
    load_env()
    list_only = "--list" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    query = args[0] if args else "抽纸"

    url = endpoint(os.getenv("SHOP_MCP_URL", "").strip() or "https://api.wantobuy.com.cn/mcp/")
    key = os.getenv("SHOP_MCP_KEY", "").strip()
    if not key:
        no_key()
        return

    client = MCPClient(url, key)
    try:
        info = client.initialize()
        server = (info.get("serverInfo") or {}).get("name", "?")
        print(f"已连接 {server}（protocol={info.get('protocolVersion')}）")

        tools = client.list_tools()
        names = [t.get("name", "") for t in tools]
        if list_only:
            print(f"工具 {len(names)} 个：")
            for name in names:
                print(f"  {name}")
            return
        print(f"工具 {len(names)} 个：{', '.join(names[:12])}{' …' if len(names) > 12 else ''}")

        if "product_search" not in names:
            print("当前 Endpoint 没有 product_search，跳过调用")
            return

        result = client.call_tool("product_search", {"query": query})
        text = "".join(
            c.get("text", "") for c in (result.get("content") or []) if isinstance(c, dict)
        )
        print(f"\nproduct_search({query!r}) 返回：\n{text[:2000]}")
    except (MCPError, httpx.HTTPError) as exc:
        print(f"连接官方 MCP 失败：{exc}\n")
        show_official_tools()


if __name__ == "__main__":
    main()
