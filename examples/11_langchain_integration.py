"""11 · 已有 LangChain Agent 集成 ShopAgent（方案 A：包成子 Agent 工具）。

适合场景：你已经有一个基于 LangChain `create_agent` 的通用助手（有自己的 ChatModel、工具和提示词），
想给它加上电商购物能力，但不打算推翻现有逻辑。

集成要点：
1. 共享同一个 LangChain ChatModel 实例：直接传给 `ShopAgent(llm=existing_chat_model)`。
2. 子 Agent 封装：`async for event in shop_agent.stream(...)` 包进一个 LangChain `@tool("shop_expert")`。
3. 身份与卡片解耦：
   - 买家身份 `user_ref` 由宿主用 `contextvars` 从登录态注入，外层模型不需要也不应该编造它；
   - 商品卡 / 购物车卡（`BlockEvent`）旁路收集交给宿主前端渲染；
   - 外层模型只收到一段纯文本摘要，不会被大段商品 JSON 撑爆上下文。

运行方式：
    PYTHONPATH=./src python examples/11_langchain_integration.py                  # 零 Key 默认跑 3 轮演示
    PYTHONPATH=./src python examples/11_langchain_integration.py "帮我找抽纸"       # 指定问题

接真实模型 / 官方 MCP：在 examples/.env 里配置 SHOP_LLM_API_KEY（及可选的 SHOP_MCP_URL、SHOP_MCP_KEY）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from _env import describe, llm_config, load_env, mcp_spec, store_spec
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool as lc_tool
from pydantic import Field

from shop_agent import BlockEvent, ErrorEvent, FunctionToolSource, MCPToolSource, ShopAgent, TextDelta, tool
from shop_agent.packs.ecommerce import EcommercePack

# 宿主请求上下文：每轮请求开始前由后端写入，子 Agent 工具里读取
BUYER_CTX: ContextVar[dict[str, Any]] = ContextVar("buyer_ctx")


# ============================================================================
# 第 1 步：准备电商能力（ShopAgent）
# ============================================================================
_CARTS: dict[str, dict[int, dict[str, Any]]] = {}  # 离线演示用：按 user_ref 隔离购物车


@tool(name="product_search", description="按关键词搜索商品")
def local_product_search(args):
    return {
        "products": [
            {
                "sku_id": 54457,
                "product_id": 57465,
                "title": "心相印 抽纸 3 层 120 抽 24 包 整箱装",
                "price_yuan": "39.90",
                "shop_name": "demo-shop",
                "purchase_mode": "direct",
            },
            {
                "sku_id": 23274,
                "product_id": 57466,
                "title": "洁柔 抽纸 4 层 90 抽 20 包",
                "price_yuan": "29.90",
                "shop_name": "demo-shop",
                "purchase_mode": "direct",
            },
        ],
        "total": 2,
    }


@tool(name="cart_add", description="把指定 sku 加入购物车")
def local_cart_add(args):
    uid = str(args.get("agent_user_ref") or "anonymous")
    sku_id = int(args.get("sku_id", 54457))
    qty = int(args.get("quantity", 1))
    title = "心相印 抽纸 3 层 120 抽 24 包 整箱装" if sku_id == 54457 else "洁柔 抽纸 4 层 90 抽 20 包"
    price = "39.90" if sku_id == 54457 else "29.90"
    items = _CARTS.setdefault(uid, {})
    prev = items.get(sku_id, {"quantity": 0})
    items[sku_id] = {"sku_id": sku_id, "title": title, "quantity": prev["quantity"] + qty, "price_yuan": price}
    cart_items = list(items.values())
    total = sum(float(i["price_yuan"]) * i["quantity"] for i in cart_items)
    return {"cart": {"items": cart_items, "total_yuan": f"{total:.2f}"}}


def build_shop_agent(llm: Any) -> ShopAgent:
    spec = mcp_spec()
    tools = MCPToolSource(spec) if spec else FunctionToolSource(local_product_search, local_cart_add)
    return ShopAgent(
        llm=llm,
        tools=tools,
        store=store_spec("memory"),
        plan="react",
        protocol="rich",
        plugins=[EcommercePack()],
    )


# ============================================================================
# 第 2 步：把 ShopAgent 包成一个 LangChain 工具（这就是方案 A 的核心，约 25 行）
# ============================================================================
def make_shop_expert_tool(shop_agent: ShopAgent):
    @lc_tool("shop_expert", description="电商购物专家。凡是找商品、选购建议、加入购物车等购物需求，交给它处理。参数 query 填买家的购物诉求原文。")
    async def shop_expert(query: str) -> str:
        ctx = BUYER_CTX.get({})
        user_ref = str(ctx.get("user_ref") or "anonymous")
        cards_out: list[dict[str, Any]] = ctx.setdefault("cards", [])

        texts: list[str] = []
        async for ev in shop_agent.stream(f"shop-{user_ref}", query, user_ref=user_ref):
            if isinstance(ev, TextDelta):
                texts.append(ev.text)
            elif isinstance(ev, BlockEvent):
                # 卡片不返回给外层模型，收集起来由宿主前端直接渲染
                cards_out.append({"card_type": ev.block.card_type, "data": ev.block.data})
            elif isinstance(ev, ErrorEvent):
                return f"购物服务暂时异常（{ev.code}），请稍后重试。"

        reply = "".join(texts).strip() or "已为您整理好商品信息。"
        # 返回给外层 LangChain Agent 的只是一段精简文本摘要
        return f"{reply[:600]}（已向用户推送 {len(cards_out)} 张商品/购物车卡片）"

    return shop_expert


# ============================================================================
# 第 3 步：你原有的 LangChain 通用助手（新增 shop_expert 和它自己的工具共存）
# ============================================================================
@lc_tool
def current_time() -> str:
    """返回当前时间。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def build_outer_agent(llm: Any, shop_agent: ShopAgent):
    return create_agent(
        model=llm,
        tools=[current_time, make_shop_expert_tool(shop_agent)],
        system_prompt="你是生活助手。时间天气等非购物问题自己回答；找商品、买抽纸、加购物车一律调用 shop_expert 工具。",
    )


# ============================================================================
# 第 4 步：宿主调用（传入登录态 user_ref，渲染文字 + 卡片）
# ============================================================================
async def ask(outer_agent: Any, user_ref: str, question: str) -> None:
    print(f"\n>>> [{user_ref}] {question}")
    ctx: dict[str, Any] = {"user_ref": user_ref, "cards": []}
    token = BUYER_CTX.set(ctx)
    try:
        result = await outer_agent.ainvoke({"messages": [("user", question)]})
    finally:
        BUYER_CTX.reset(token)

    messages = result.get("messages", [])
    last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage) and m.content), None)
    print(f"助手回复：{last_ai.content if last_ai else ''}")
    for c in ctx["cards"]:
        print(f"[前端渲染卡片] {c['card_type']}: {json.dumps(c['data'], ensure_ascii=False)[:120]}")


# ============================================================================
# 离线规则模型（仅在未配置 SHOP_LLM_API_KEY 时使用，让示例零配置也能跑通整条链路）
# ============================================================================
class RuleChatModel(BaseChatModel):
    """极简规则 ChatModel：模拟外层 LangChain 模型和内层 ShopAgent 模型的决策。

    当外层模型和内层模型共享这一个实例时，会根据收到的消息内容自动区分当前角色。
    """

    calls: dict[str, int] = Field(default_factory=dict)

    @property
    def _llm_type(self) -> str:
        return "rule-scripted"

    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        return self

    def _decide(self, messages: list[Any]) -> AIMessage:
        last = messages[-1]
        if isinstance(last, ToolMessage):
            text = str(last.content)
            if last.name == "current_time":
                return AIMessage(content=f"现在是 {text}。")
            if last.name == "shop_expert":
                return AIMessage(content=text)
            if last.name == "product_search":
                return AIMessage(content="为您找到了几款抽纸商品，款式和价格见下方商品卡片。")
            if last.name == "cart_add":
                if "error" in text.lower():
                    return AIMessage(content=f"加购未成功（{text[:80]}），如需购物请先登录后再试。")
                return AIMessage(content="已为您加入购物车，详情见购物车卡片。")
            return AIMessage(content="已为您处理完毕。")

        user_text = str(last.content) if isinstance(last, HumanMessage) else ""
        if "几点" in user_text or "时间" in user_text:
            return AIMessage(
                content="",
                tool_calls=[{"name": "current_time", "args": {}, "id": "t1", "type": "tool_call"}],
            )
        if "加购" in user_text or "购物车" in user_text or "第一个" in user_text:
            # 外层命中购物意图 → 委派给 shop_expert；若当前已是 ShopAgent 内部循环 → 直接调 cart_add
            if self._is_inner(messages):
                return AIMessage(
                    content="",
                    tool_calls=[{"name": "cart_add", "args": {"sku_id": 54457, "quantity": 1}, "id": "c1", "type": "tool_call"}],
                )
            return AIMessage(
                content="",
                tool_calls=[{"name": "shop_expert", "args": {"query": user_text}, "id": "s1", "type": "tool_call"}],
            )
        if self._is_inner(messages):
            return AIMessage(
                content="",
                tool_calls=[{"name": "product_search", "args": {"query": user_text}, "id": "p1", "type": "tool_call"}],
            )
        return AIMessage(
            content="",
            tool_calls=[{"name": "shop_expert", "args": {"query": user_text}, "id": "s2", "type": "tool_call"}],
        )

    @staticmethod
    def _is_inner(messages: list[Any]) -> bool:
        sys_text = " ".join(str(m.content) for m in messages if getattr(m, "type", "") == "system")
        # 内层 ShopAgent 的 system prompt 不含外层「生活助手」标识
        return "生活助手" not in sys_text

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:  # type: ignore[override]
        return ChatResult(generations=[ChatGeneration(message=self._decide(messages))])

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):  # type: ignore[override]
        msg = self._decide(list(messages))
        if msg.content and isinstance(msg.content, str):
            for ch in msg.content:
                yield ChatGenerationChunk(message=AIMessageChunk(content=ch))
        for i, call in enumerate(msg.tool_calls or []):
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {
                            "name": call["name"],
                            "args": json.dumps(call.get("args") or {}, ensure_ascii=False),
                            "id": call.get("id") or f"call_{i}",
                            "index": i,
                        }
                    ],
                )
            )


async def main() -> None:
    load_env()
    cfg = llm_config()
    if cfg is not None:
        from shop_agent.adapters.llm import build_llm

        # 真实模式：复用同一个 ChatModel 实例给外层与内层（生产也可传两个不同模型）
        shared_llm = build_llm(cfg)
    else:
        # 本地假工具只有 product_search / cart_add，内置电商包里其余技能的缺工具 warning 属预期，压掉保持输出干净
        logging.getLogger("shop_agent.skills").setLevel(logging.ERROR)
        shared_llm = RuleChatModel()

    shop_agent = build_shop_agent(shared_llm)
    outer_agent = build_outer_agent(shared_llm, shop_agent)

    print(describe())
    try:
        queries = sys.argv[1:] or ["现在几点", "帮我找抽纸", "把第一个加入购物车"]
        for q in queries:
            await ask(outer_agent, "buyer-001", q)
    finally:
        await shop_agent.aclose()


if __name__ == "__main__":
    asyncio.run(main())
