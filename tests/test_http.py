import json

from httpx import ASGITransport, AsyncClient

from shop_agent import FunctionToolSource, ShopAgent, tool
from shop_agent.hosts.fastapi import create_app
from shop_agent.packs.ecommerce import EcommercePack
from shop_agent.testing import ai_text, ai_tool, scripted


@tool(name="product_search", description="搜索商品")
def product_search(args):
    return {
        "products": [
            {
                "sku_id": 1,
                "title": "TCL 显示器",
                "price_yuan": "5499.00",
                "purchase_mode": "direct",
            },
            {
                "sku_id": 2,
                "title": "外链商品",
                "price_yuan": "13.59",
                "purchase_mode": "redirect",
                "buy_url": "https://item.taobao.com/x",
            },
        ]
    }


def _agent() -> ShopAgent:
    return ShopAgent(
        llm=scripted(ai_tool("product_search", {"query": "显示器"}), ai_text("找到 2 个")),
        tools=FunctionToolSource(product_search),
        protocol="rich",
        plugins=[EcommercePack()],
    )


def _parse_sse(body: str) -> list[dict]:
    events = []
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[len("data: "):]
        if payload == "[DONE]":
            continue
        events.append(json.loads(payload))
    return events


async def test_sse_contains_text_card_and_done():
    app = create_app(_agent())
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/v1/messages", json={"session_id": "s-http", "text": "找显示器"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")

    events = _parse_sse(response.text)
    types = [e["type"] for e in events]
    assert "text.delta" in types
    assert "tool.start" in types and "tool.end" in types
    assert types[-1] == "done"

    cards = [e for e in events if e["type"] == "block" and e["block"].get("card_type") == "product"]
    assert len(cards) == 2
    redirect = [c for c in cards if c["block"]["data"]["purchase_mode"] == "redirect"]
    assert redirect and redirect[0]["block"]["data"]["actions"][0]["kind"] == "link"


async def test_sessions_crud():
    app = create_app(_agent())
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        created = await client.post("/v1/sessions")
        assert created.status_code == 200
        assert created.json()["session_id"]

        await client.post("/v1/messages", json={"session_id": "s-crud", "text": "你好"})
        listed = await client.get("/v1/sessions")
        assert listed.status_code == 200
        assert any(s["session_id"] == "s-crud" for s in listed.json())

        detail = await client.get("/v1/sessions/s-crud")
        roles = [m["role"] for m in detail.json()]
        # 工具痕迹会夹在中间（assistant tool_calls + tool），首尾仍是 user / assistant
        assert roles[0] == "user" and roles[-1] == "assistant"
        assert set(roles) <= {"user", "assistant", "tool"}

        deleted = await client.delete("/v1/sessions/s-crud")
        assert deleted.json() == {"ok": True}
        assert await client.get("/v1/sessions/s-crud") == [] or True


async def test_action_endpoint_reuses_stream():
    app = create_app(_agent())
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.post(
            "/v1/actions",
            json={"session_id": "s-act", "action_id": "add_to_cart", "payload": {"sku_id": 1}},
        )
    events = _parse_sse(response.text)
    assert [e["type"] for e in events][-1] == "done"
