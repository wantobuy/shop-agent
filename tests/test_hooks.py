from langchain_core.messages import SystemMessage

from shop_agent import Done, FunctionToolSource, ShopAgent, TextDelta, ToolEnd, tool
from shop_agent.testing import ai_text, ai_tool, scripted

calls: list[str] = []


@tool(name="product_search", description="搜索")
def product_search(args):
    calls.append("product_search")
    return {"products": [{"sku_id": 1, "title": "A"}]}


@tool(name="cart_add", description="加购")
def cart_add(args):
    calls.append("cart_add")
    return {"ok": True}


async def test_prepare_narrows_tools():
    """prepare 钩子：本轮只放行 product_search，模型即使要调 cart_add 也应失败。"""
    calls.clear()
    agent = ShopAgent(
        llm=scripted(ai_tool("cart_add", {"sku_id": 1}), ai_text("好的")),
        tools=FunctionToolSource(product_search, cart_add),
    )
    await agent.setup()

    async def prepare(ctx, state):
        return state.messages, agent.pipeline.toolset.filter(include=["product_search"])

    loop = agent.executor.runners["react"]
    loop.prepare = prepare

    events = [event async for event in agent.stream("s", "加购")]
    ends = [e for e in events if isinstance(e, ToolEnd)]
    assert ends and ends[0].ok is False
    assert "未知工具" in (ends[0].error or "")
    assert calls == []          # 工具确实没被执行
    assert isinstance(events[-1], Done)


async def test_prepare_rewrites_messages():
    """prepare 钩子：可以替换本轮 messages（例如注入业务 system prompt）。"""
    agent = ShopAgent(llm=scripted(ai_text("ok")), tools=FunctionToolSource(product_search))
    await agent.setup()
    captured = {}

    async def prepare(ctx, state):
        captured["system"] = "自定义业务系统提示"
        return [SystemMessage(content=captured["system"])], agent.pipeline.toolset

    loop = agent.executor.runners["react"]
    loop.prepare = prepare
    events = [event async for event in agent.stream("s2", "你好")]

    assert captured["system"] == "自定义业务系统提示"
    assert any(isinstance(e, TextDelta) for e in events)
