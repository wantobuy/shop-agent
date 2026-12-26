"""12 · 把 ShopAgent 接入 LangGraph（方案 B：包成自定义 node）。

适合场景：你在用 LangGraph `StateGraph` 做多节点编排（意图路由 / 多个专家节点 /
条件边分发），想把「电商购物」作为图里的一个节点接入，而不是包成工具。

集成要点：
1. 共享同一个 LangChain ChatModel 实例：外层推理节点和内层 ShopAgent 共用它
   （生产也可以是两个不同模型，只取决于你怎么传 `ShopAgent(llm=...)`）。
2. 自定义节点 `shop_node`：内部 `async for ev in shop_agent.stream(...)`，
   把 `TextDelta` 拼成一段 AIMessage 写回 state，`BlockEvent` 写入 `state["cards"]`
   由宿主前端渲染，不污染消息历史。
3. 路由 `route()`：命中购物意图走 `shop_node`，否则走普通 LLM 节点（带自己的工具）。
4. 买家身份 `user_ref` 不进 state 文本，由宿主在每次请求前从登录态注入（这里用
   闭包变量模拟后端登录上下文），模型不该编造也不该看到。

运行方式：
    PYTHONPATH=./src python examples/12_langgraph_integration.py                  # 零 Key 默认跑 3 轮演示
    PYTHONPATH=./src python examples/12_langgraph_integration.py "帮我找抽纸"       # 指定问题

接真实模型 / 官方 MCP：在 examples/.env 里配置 SHOP_LLM_API_KEY（及可选的 SHOP_MCP_URL、SHOP_MCP_KEY）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime
from typing import Any, TypedDict

from _env import describe, llm_config, load_env, mcp_spec, store_spec
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool as lc_tool
from langgraph.graph import END, START, StateGraph

from shop_agent import BlockEvent, ErrorEvent, FunctionToolSource, MCPToolSource, ShopAgent, TextDelta, tool
from shop_agent.packs.ecommerce import EcommercePack

# ============================================================================
# 第 1 步：电商能力（ShopAgent），与示例 11 一致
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
# 第 2 步：图的 State（messages 走 add_messages reducer，cards 旁路给前端）
# ============================================================================
class GraphState(TypedDict, total=False):
    messages: list[Any]  # 与普通聊天图一样用消息列表
    intent: str  # 路由器判定的意图，只用于条件边，不进消息历史
    cards: list[dict[str, Any]]  # 商品/购物车卡片，只增不减，由前端渲染


# ============================================================================
# 第 3 步：三个节点 + 一个路由（这是方案 B 的核心）
# ============================================================================
@lc_tool
def current_time() -> str:
    """返回当前时间。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


ROUTER_PROMPT = "你是意图路由器。只输出一个词：shopping 或 chat。购物/找商品/加购物车选 shopping，其余选 chat。"


def build_graph(llm: Any, shop_agent: ShopAgent) -> Any:
    # --- 宿主登录态：真实后端里这里取 session / JWT 解析结果 ---
    current_user_ref: dict[str, str] = {"value": "anonymous"}

    async def router_node(state: GraphState) -> dict[str, Any]:
        last = state["messages"][-1]
        decision = await llm.ainvoke([SystemMessage(ROUTER_PROMPT), HumanMessage(str(last.content))])
        # 意图只写进 state 供条件边读取，不写进 messages，避免污染下游节点的上下文
        return {"intent": str(decision.content).strip().lower()}

    async def chat_node(state: GraphState) -> dict[str, Any]:
        bound = llm.bind_tools([current_time])
        msgs = [
            SystemMessage(content="你是生活助手。时间问题调用 current_time 工具，其余直接回答。"),
            *state["messages"],
        ]
        reply = await bound.ainvoke(msgs)
        if reply.tool_calls:
            call = reply.tool_calls[0]
            result = current_time.invoke(call.get("args") or {})
            followup = await bound.ainvoke(
                [*msgs, reply, ToolMessage(content=result, name=call["name"], tool_call_id=call["id"])]
            )
            final = followup if getattr(followup, "content", None) else AIMessage(content=str(result))
            return {"messages": [reply, ToolMessage(content=result, name=call["name"], tool_call_id=call["id"]), final]}
        return {"messages": [reply]}

    async def shop_node(state: GraphState) -> dict[str, Any]:
        user_ref = current_user_ref["value"]
        query = str(state["messages"][-1].content)
        cards: list[dict[str, Any]] = []
        texts: list[str] = []
        async for ev in shop_agent.stream(f"shop-{user_ref}", query, user_ref=user_ref):
            if isinstance(ev, TextDelta):
                texts.append(ev.text)
            elif isinstance(ev, BlockEvent):
                cards.append({"card_type": ev.block.card_type, "data": ev.block.data})
            elif isinstance(ev, ErrorEvent):
                texts.append(f"购物服务暂时异常（{ev.code}），请稍后重试。")
        reply = "".join(texts).strip() or "已为您整理好商品信息。"
        return {"messages": [AIMessage(content=reply)], "cards": cards}

    def route(state: GraphState) -> str:
        intent = state.get("intent") or ""
        return "shop_node" if "shopping" in intent or "购物" in intent else "chat_node"

    graph = StateGraph(GraphState)
    graph.add_node("router", router_node)
    graph.add_node("chat_node", chat_node)
    graph.add_node("shop_node", shop_node)
    graph.add_edge(START, "router")
    graph.add_conditional_edges("router", route, {"shop_node": "shop_node", "chat_node": "chat_node"})
    graph.add_edge("chat_node", END)
    graph.add_edge("shop_node", END)
    compiled = graph.compile()

    # 暴露给宿主：每次请求前注入当前买家身份（生产从登录态取）
    def set_user_ref(uid: str) -> None:
        current_user_ref["value"] = uid

    return compiled, set_user_ref


# ============================================================================
# 第 4 步：宿主调用（注入登录态，渲染文字 + 卡片）
# ============================================================================
async def ask(graph: Any, set_user_ref: Any, user_ref: str, question: str) -> None:
    print(f"\n>>> [{user_ref}] {question}")
    set_user_ref(user_ref)
    result = await graph.ainvoke({"messages": [HumanMessage(content=question)], "cards": []})
    last = result["messages"][-1]
    print(f"助手回复：{last.content}")
    for c in result.get("cards", []):
        print(f"[前端渲染卡片] {c['card_type']}: {json.dumps(c['data'], ensure_ascii=False)[:120]}")


# ============================================================================
# 离线规则模型（仅在未配置 SHOP_LLM_API_KEY 时使用，让示例零配置也能跑通整条链路）
# ============================================================================
class RuleChatModel(BaseChatModel):
    """极简规则 ChatModel：模拟 LangGraph 外层节点与内层 ShopAgent 模型的决策。

    通过 system prompt 内容自动区分当前角色：
    - 外层（意图路由 / 生活助手）system 里含「路由器」或「生活助手」；
    - 内层（ShopAgent）system 来自电商包，含「电商购物助手」。
    """

    @property
    def _llm_type(self) -> str:
        return "rule-scripted"

    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        return self

    @staticmethod
    def _sys_text(messages: list[Any]) -> str:
        return " ".join(str(m.content) for m in messages if isinstance(m, SystemMessage))

    def _decide(self, messages: list[Any]) -> AIMessage:
        sys_text = self._sys_text(messages)
        last = messages[-1]

        # 外层路由器：只输出一个词
        if "路由器" in sys_text:
            user_text = str(last.content) if isinstance(last, HumanMessage) else ""
            shopping = any(k in user_text for k in ("找", "买", "抽纸", "购物车", "加购", "商品", "加入"))
            return AIMessage(content="shopping" if shopping else "chat")

        # 内层 ShopAgent 循环
        if "电商购物助手" in sys_text:
            if isinstance(last, ToolMessage):
                if last.name == "product_search":
                    return AIMessage(
                        content="为您找到两款抽纸：心相印 24 包整箱 39.9 元、洁柔 20 包 29.9 元，详见商品卡片。"
                    )
                if last.name == "cart_add":
                    return AIMessage(content="已为您加入购物车，详见购物车卡片。")
                return AIMessage(content="已为您处理。")
            # 新一轮 HumanMessage：按意图决定先搜商品还是直接加购
            user_text = str(last.content) if isinstance(last, HumanMessage) else ""
            if "加购" in user_text or "购物车" in user_text or "加入" in user_text:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "cart_add", "args": {"sku_id": 54457, "quantity": 1}, "id": "c1", "type": "tool_call"}
                    ],
                )
            return AIMessage(
                content="",
                tool_calls=[{"name": "product_search", "args": {"query": user_text}, "id": "p1", "type": "tool_call"}],
            )

        # 外层生活助手
        if isinstance(last, ToolMessage):
            if last.name == "current_time":
                return AIMessage(content=f"现在是 {last.content}。")
            return AIMessage(content="已为您处理。")
        user_text = str(last.content) if isinstance(last, HumanMessage) else ""
        if "几点" in user_text or "时间" in user_text or "现在" in user_text:
            return AIMessage(
                content="",
                tool_calls=[{"name": "current_time", "args": {}, "id": "t1", "type": "tool_call"}],
            )
        return AIMessage(content=f"收到：{user_text}，这是普通生活问题的回复。")

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:  # type: ignore[override]
        return ChatResult(generations=[ChatGeneration(message=self._decide(list(messages)))])


async def main() -> None:
    load_env()
    cfg = llm_config()
    if cfg is not None:
        from shop_agent.adapters.llm import build_llm

        # 真实模式：外层节点与内层 ShopAgent 共享同一个 ChatModel 实例
        shared_llm = build_llm(cfg)
    else:
        # 本地假工具只有 product_search / cart_add，内置电商包里其余技能的缺工具 warning 属预期，压掉保持输出干净
        logging.getLogger("shop_agent.skills").setLevel(logging.ERROR)
        shared_llm = RuleChatModel()

    shop_agent = build_shop_agent(shared_llm)
    graph, set_user_ref = build_graph(shared_llm, shop_agent)

    print(describe())
    try:
        queries = sys.argv[1:] or ["现在几点", "帮我找抽纸", "把第一个加入购物车"]
        for q in queries:
            await ask(graph, set_user_ref, "buyer-001", q)
    finally:
        await shop_agent.aclose()


if __name__ == "__main__":
    asyncio.run(main())
