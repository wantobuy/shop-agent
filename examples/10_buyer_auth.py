"""10 · 买家身份：匿名 ref → 手机号注册 → 迁移购物车 → 用注册身份跑 Agent。

    PYTHONPATH=./src python examples/10_buyer_auth.py             # mock 短信通道自动带回 dev_code，全程免输入
    PYTHONPATH=./src python examples/10_buyer_auth.py --phone 13800138000

环境变量（见 .env.example）：
    SHOP_MCP_URL / SHOP_MCP_KEY / SHOP_MCP_SELLER_SLUG   官方 MCP（不配则用本地假工具）
    DEMO_AGENT_CODE   demo 店 agent_code，默认 demo-shop
    A2A_INTERNAL_TOKEN 内部接口鉴权头（a2a 侧配了 INTERNAL_API_TOKEN 时必填）
    DEMO_SMS_CODE     非交互运行时直接指定验证码（不指定则提示输入）

平台权限模型：
  - 匿名 ref（identity_type=anonymous）：默认 scopes=["read"]，只能搜商品/看详情。
  - 注册买家（ref=手机号）：scopes=["read","cart","order"]，可加购/下单。
  - JWT 由你自己的后端签发，a2a 只做数据真相源。

本示例流程：
  1) 以匿名 ref `visitor-001` 跑一轮（搜商品 OK，尝试加购会被 scope_required 拦）。
  2) send-code + register 注册手机号（已注册则自动 login）。
  3) 调 merge-anonymous 把匿名访客的数据迁到注册用户。
  4) 以手机号当 user_ref 再跑一轮，加购成功。
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Any

import httpx
from _env import ThinkingPrinter, llm_config, load_env, mcp_spec

from shop_agent import (
    BlockEvent,
    ErrorEvent,
    FunctionToolSource,
    MCPToolSource,
    ShopAgent,
    TextDelta,
    Thinking,
    ToolEnd,
    tool,
)
from shop_agent.packs.ecommerce import EcommercePack

load_env()

A2A_BASE = (os.getenv("A2A_BASE_URL") or os.getenv("SHOP_MCP_URL", "http://127.0.0.1:8000")).rstrip("/")
# 从 .../mcp/ 推导后端根地址
if A2A_BASE.endswith("/mcp"):
    A2A_BASE = A2A_BASE[:-4]
AGENT_CODE = os.getenv("DEMO_AGENT_CODE", "demo-shop")
MOCK_PHONE = os.getenv("DEMO_PHONE", "13800138000")
PASSWORD = os.getenv("DEMO_PASSWORD", "demo123456")


# ---------- a2a buyer API 最小客户端（同步 httpx，只在主流程用一次） ----------
def _http() -> httpx.Client:
    return httpx.Client(base_url=A2A_BASE, timeout=10.0)


def resolve_agent(http: httpx.Client, code: str) -> int:
    r = http.get("/api/agents/resolve", params={"code": code})
    r.raise_for_status()
    return int(r.json()["agent_id"])


def send_code(http: httpx.Client, agent_id: int, phone: str) -> str:
    """发验证码，返回 dev_code（仅 mock 通道有；真实通道返回空串）。

    429 冷却期时若响应里带 dev_code（mock 模式）也直接复用。
    """
    r = http.post("/api/v1/buyer/auth/send-code", json={"agent_id": agent_id, "phone": phone})
    if r.status_code == 429:
        detail = r.json().get("detail", {})
        dev_code = detail.get("dev_code", "") if isinstance(detail, dict) else ""
        msg = detail.get("message", "发送过于频繁") if isinstance(detail, dict) else "发送过于频繁"
        if dev_code:
            print(f"  [send-code] 冷却期内复用已有验证码：{dev_code}")
            return dev_code
        print(f"  [send-code] 发送受限（{msg}），请输入最近收到的一条验证码")
        return ""
    if r.status_code >= 400:
        raise SystemExit(f"send-code 失败 {r.status_code}: {r.text[:200]}")
    data = r.json()
    dev_code = data.get("dev_code", "")
    if dev_code:
        print(f"  [send-code] mock 通道直接返回 dev_code={dev_code}（生产环境不会返回此字段）")
    else:
        print(f"  [send-code] {data.get('message')} provider={data.get('provider')}")
    return dev_code


def resolve_code(dev_code: str) -> str:
    """确定最终使用的验证码：DEMO_SMS_CODE > 接口返回的 dev_code > 交互输入。

    交互输入在本地校验 6 位数字，避免空串/短串提交到服务端触发 422。
    """
    env_code = os.getenv("DEMO_SMS_CODE", "").strip()
    if env_code:
        print(f"  [mock] 使用环境变量 DEMO_SMS_CODE={env_code}")
        return env_code
    if dev_code:
        return dev_code
    if not sys.stdin.isatty():
        raise SystemExit("非交互环境且未拿到 dev_code：请设置 DEMO_SMS_CODE=<6位验证码> 后重跑")
    while True:
        code = input("  请输入收到的 6 位短信验证码> ").strip()
        if code.isdigit() and len(code) == 6:
            return code
        print("  验证码必须是 6 位数字，请重新输入")


def register(http: httpx.Client, agent_id: int, phone: str, code: str, nickname: str) -> dict:
    body = {"agent_id": agent_id, "phone": phone, "code": code, "nickname": nickname, "password": PASSWORD}
    r = http.post("/api/v1/buyer/auth/register", json=body)
    if r.status_code == 409:
        print(f"  [register] 已存在，改走 login: {r.json().get('detail')}")
        return login(http, agent_id, phone)
    r.raise_for_status()
    data = r.json()
    print(f"  [register] user_ref={data['user_id']} nickname={data.get('nickname')} is_new={data.get('is_new')}")
    return data


def login(http: httpx.Client, agent_id: int, phone: str) -> dict:
    r = http.post("/api/v1/buyer/auth/login", json={"agent_id": agent_id, "login": phone, "password": PASSWORD})
    r.raise_for_status()
    data = r.json()
    print(f"  [login] user_ref={data['user_id']} is_new={data.get('is_new')}")
    return data


# ---------- 本地假工具（演示用，不依赖真实 MCP） ----------
@tool(name="product_search", description="按关键词搜索商品")
def product_search(args):
    return {"products": [{"sku_id": 54457, "title": "心相印抽纸 24 包", "price_yuan": "39.90"}], "total": 1}


@tool(name="cart_view", description="查看当前用户的购物车")
def cart_view(args):
    # 工具通过 agent_user_ref 感知身份；这里假回显
    return {"cart": {"items": [], "total_yuan": "0.00"}, "note": "购物车按 user_ref 隔离"}


def build_agent() -> ShopAgent:
    """有 MCP Key 就连真实官方 MCP（演示真实权限差异），否则用本地假工具。"""
    llm = llm_config()
    if llm is None:
        from shop_agent.testing import ai_text, ai_tool, scripted

        llm = scripted(
            ai_tool("product_search", {"query": "抽纸"}, call_id="c1"),
            ai_text("为您找到抽纸商品（匿名访客只能浏览，注册后可加购）。"),
            ai_tool("cart_add", {"sku_id": 54457, "quantity": 1}, call_id="c2"),
            ai_text("当前是匿名身份，暂无加购权限，注册后即可加购。"),
            ai_tool("product_search", {"query": "抽纸"}, call_id="c3"),
            ai_text("已为您找到商品，正在加入购物车。"),
            ai_tool("cart_add", {"sku_id": 54457, "quantity": 1}, call_id="c4"),
            ai_text("已加入购物车。"),
        )

    spec = mcp_spec()
    tools: Any
    if spec is not None:
        tools = MCPToolSource(spec)
        print(f"tools=官方 MCP ({spec.url})")
    else:
        tools = FunctionToolSource(product_search, cart_view)
        print("tools=本地假工具（未配 SHOP_MCP_URL/KEY）")

    return ShopAgent(
        llm=llm,
        tools=tools,
        store="memory",
        plan="react",
        protocol="rich",
        plugins=[EcommercePack()],
    )


async def run_as(agent: ShopAgent, user_ref: str, message: str) -> None:
    print(f"\n>>> user_ref={user_ref}  ::  {message}")
    thinking = ThinkingPrinter()
    async for event in agent.stream(f"session-{user_ref}", message, user_ref=user_ref):
        if isinstance(event, Thinking):
            thinking()
        elif isinstance(event, ToolEnd):
            print(f"    [tool] {event.name} ok={event.ok}")
        elif isinstance(event, BlockEvent):
            print(f"    [card] {event.block.card_type}")
        elif isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
        elif isinstance(event, ErrorEvent):
            print(f"    [error] {event.code}: {event.message}")
    print()


async def merge_anonymous(http: httpx.Client, agent_id: int, anon_ref: str, reg_ref: str) -> dict:
    """注册成功后调用：把匿名访客的购物车/选品台搬到注册用户名下。"""
    r = http.post(
        "/api/v1/buyer/merge-anonymous",
        json={"anonymous_ref": anon_ref, "registered_ref": reg_ref, "agent_id": agent_id},
        headers={"X-Internal-Token": os.getenv("A2A_INTERNAL_TOKEN", "")},
    )
    r.raise_for_status()
    data = r.json()
    print(f"  [merge] {data.get('migrated')} {data.get('message', '')}")
    return data


def reset_password(http: httpx.Client, agent_id: int, phone: str, code: str, new_password: str) -> dict:
    """忘记密码：短信验证码重置。"""
    r = http.post(
        "/api/v1/buyer/auth/reset-password",
        json={"phone": phone, "code": code, "new_password": new_password, "agent_id": agent_id},
    )
    r.raise_for_status()
    data = r.json()
    print(f"  [reset-password] {data.get('message')}")
    return data


async def main() -> None:
    load_env()
    phone = MOCK_PHONE
    if "--phone" in sys.argv:
        i = sys.argv.index("--phone")
        phone = sys.argv[i + 1]

    with _http() as http:
        # 1) 解析 agent
        try:
            agent_id = resolve_agent(http, AGENT_CODE)
        except Exception as exc:
            raise SystemExit(
                f"无法解析 agent_code={AGENT_CODE!r}（{exc}）。\n"
                f"请先在 a2a 创建 demo 店铺并开通 Agent，或设置 DEMO_AGENT_CODE。"
            )
        print(f"agent_code={AGENT_CODE} → agent_id={agent_id}")

        # 2) 先以匿名访客身份跑一轮：搜商品 OK，加购会被 scope_required 拦
        agent = build_agent()
        try:
            ANON_REF = "visitor-001"
            await run_as(agent, ANON_REF, "找抽纸")
            await run_as(agent, ANON_REF, "把第一个加入购物车（预期提示无权限）")

            # 3) 注册手机号（已存在则登录）
            dev_code = send_code(http, agent_id, phone)
            code = resolve_code(dev_code)
            try:
                auth = register(http, agent_id, phone, code, nickname="Demo买家")
            except httpx.HTTPStatusError as exc:
                raise SystemExit(
                    f"注册/登录失败 {exc.response.status_code}：{exc.response.text[:300]}\n"
                    f"提示：若是验证码错误/过期，重跑脚本即可获取新的 dev_code。"
                )
            user_ref = auth["user_id"]

            # 4) ★ 关键一步：把匿名访客的购物车/选品台迁到注册用户
            await merge_anonymous(http, agent_id, ANON_REF, user_ref)

            # 5) 用注册身份再跑两轮（现在有 cart+order scope 了）
            await run_as(agent, user_ref, "找抽纸")
            await run_as(agent, user_ref, "把第一个加入购物车")
        finally:
            await agent.aclose()

        # 6) 演示忘记密码（可选）
        if "--reset-password" in sys.argv:
            print("\n--- 忘记密码流程 ---")
            reset_dev_code = send_code(http, agent_id, phone)
            reset_code = resolve_code(reset_dev_code)
            reset_password(http, agent_id, phone, reset_code, new_password="new-pass-456")

    print("\n下一步：")
    print("  - 把手机号当 user_ref 传给 ShopAgent.stream，平台识别为已注册用户")
    print("  - 收货地址走 PATCH /api/v1/buyer/me（由你的后端带 X-Internal-Token 调用）")
    print("  - JWT 由你的后端签发；a2a 只校验密码、不签 token")
    print("  - 注册后务必调 merge-anonymous，否则匿名访客加的购物车会丢")
    print("  - 忘记密码走 /buyer/auth/reset-password（同 send-code 通道）")


if __name__ == "__main__":
    asyncio.run(main())
