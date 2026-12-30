"""计划-执行范式（完整版）：规划 → 逐步执行 → 审批断点 → 失败重规划 → 续跑。

与极简版的区别：
- 计划是一等公民：步骤落库（step_key 幂等），失败可重规划；
- 高风险工具（pay/checkout/refund）执行前暂停，产出 Approval 事件等人工确认；
- resume 从已存计划继续，跳过已完成步骤。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from langchain_core.messages import HumanMessage, SystemMessage

from ..context import ExecutionContext
from ..protocol import (
    AgentEvent,
    Approval,
    Block,
    BlockEvent,
    Done,
    ErrorEvent,
    Plan,
    Task,
    TextDelta,
)
from ..tools.pipeline import ToolPipeline
from .base import RunState
from .loop import LoopRunner

logger = logging.getLogger("shop_agent.plan")

# 注入到步骤 prompt 的商品索引上限：够模型引用、又不把上下文撑爆
# 20 个 query × 每个最多 2 件代表 = 40
_PRODUCT_INDEX_LIMIT = 40
# 每个 query 最多展示几件代表商品
_MAX_PRODUCTS_PER_QUERY = 2


def _extract_product_index(
    tool_results: list[dict],
    related_queries: list[str] | None = None,
) -> list[dict[str, Any]]:
    """从本轮共享的工具结果里按 query 分组提取商品索引。

    每个 query 最多展示 _MAX_PRODUCTS_PER_QUERY 件代表商品；
    跨 query 按 product_id 去重（同一商品在不同 query 搜到只展示一次）。

    related_queries: 若传入（本步应搜关键词），只保留 query 与关键词
        有 substring 关联的组——避免前面品类的召回结果把本步带偏
        （如步骤 3 搜药品时，被「太阳帽 0 件 ❌」诱导去补搜防晒）。
    """
    # 归一化本步关键词用于 substring 匹配
    related_norm = [q.strip() for q in (related_queries or []) if q and q.strip()]

    seen_products: set[int] = set()
    groups: list[dict[str, Any]] = []
    for result in tool_results:
        if not result.get("ok"):
            continue
        name = str(result.get("name") or "")
        if not name.startswith(("product_search", "search", "product_lookup", "product_detail")):
            continue
        query = str((result.get("args") or {}).get("query") or "")

        # B 方案过滤：只保留与本步关键词相关的 query 组
        if related_norm and query:
            q_norm = query.strip()
            if not any(rq in q_norm or q_norm in rq for rq in related_norm):
                continue
        data = result.get("data")
        # 找 products/items/list/skus 键
        found: list[dict] = []
        if isinstance(data, dict):
            for key in ("products", "items", "list", "skus"):
                val = data.get(key)
                if isinstance(val, list):
                    found = [x for x in val if isinstance(x, dict)]
                    break
        elif isinstance(data, list):
            found = [x for x in data if isinstance(x, dict)]

        # 本 query 的代表商品（跨 query 按 product_id 去重后取前 N 件）
        reps: list[dict[str, Any]] = []
        for p in found:
            # product_id 优先（跨 query 去重），fallback 到 sku_id
            product_id = p.get("product_id") or p.get("spu_id")
            if not isinstance(product_id, int):
                # SPU 结构没有 product_id 时用 matched_sku_ids[0] 兜底
                matched = p.get("matched_sku_ids")
                if isinstance(matched, list) and matched:
                    product_id = matched[0]
                else:
                    product_id = p.get("sku_id") or p.get("id")
            if not isinstance(product_id, int) or product_id in seen_products:
                continue
            seen_products.add(product_id)

            matched = p.get("matched_sku_ids")
            sku_id = matched[0] if isinstance(matched, list) and matched else (p.get("sku_id") or p.get("id"))
            title = p.get("title") or p.get("product_title") or p.get("name") or ""
            price = (
                p.get("price_yuan") or p.get("effective_price_yuan")
                or p.get("list_price_yuan") or p.get("price")
            )
            mode = p.get("purchase_mode") or p.get("sale_mode") or "direct"
            reps.append({
                "sku_id": sku_id,
                "title": str(title)[:60],
                "price": str(price) if price else "",
                "mode": str(mode),
            })
            if len(reps) >= _MAX_PRODUCTS_PER_QUERY:
                break

        groups.append({
            "query": query,
            "recall_count": len(found),
            "representatives": reps,
        })
    return groups


def _render_product_index_block(groups: list[dict[str, Any]]) -> str:
    """把商品索引（按 query 分组）渲染成 prompt 文本块；空列表返回空串。"""
    if not groups:
        return ""
    lines: list[str] = []
    total_shown = 0
    for g in groups:
        query = g["query"] or "(无 query)"
        recall = g["recall_count"]
        reps = g["representatives"]
        if recall == 0:
            lines.append(f"- 「{query}」召回 0 件 ❌")
            continue
        lines.append(f"- 「{query}」召回 {recall} 件，代表：")
        for it in reps:
            if total_shown >= _PRODUCT_INDEX_LIMIT:
                break
            price_part = f" ¥{it['price']}" if it["price"] else ""
            mode_part = "（外链）" if it["mode"] == "redirect" else ""
            lines.append(f"  - sku_id={it['sku_id']} {it['title']}{price_part}{mode_part}")
            total_shown += 1
        if total_shown >= _PRODUCT_INDEX_LIMIT:
            break
    more = f"\n（另有更多商品未列出）" if total_shown >= _PRODUCT_INDEX_LIMIT else ""
    return (
        "【已检索商品索引】以下为本轮前面步骤已查到的商品（每个 query 展示前 "
        f"{_MAX_PRODUCTS_PER_QUERY} 件代表，与下方商品卡同源）：\n"
        + "\n".join(lines)
        + more
        + "\n引用商品时必须从上述索引里取 sku_id 与标题/价格，禁止编造索引外的商品或价格。"
    )


# ---------- shared_digest：跨步骤共享的「检索结果摘要」 ----------
# 解决的问题：dedupe 只拦「同 query+filters」，但模型不知道前面召回了几件、哪些 0 条。
# digest 让每步都能看到「前面搜过什么、召回几件、哪些没搜到」，主动决策不重复搜。

def _build_digest(shared_results: list[dict]) -> dict[str, Any]:
    """从累积的 tool_results 里提取本轮检索摘要。

    返回：
    {
        "queries": ["防晒霜", "墨镜", ...],        # 本轮调过的所有 query
        "recall_counts": {"防晒霜": 12, "驱蚊液": 0},  # 每个 query 召回几件
        "empty_queries": ["驱蚊液"],                  # 召回 0 条的 query
        "total_products": 25,                         # 本轮抽到的商品总数（去重前）
    }
    """
    recall: dict[str, int] = {}
    for result in shared_results:
        if not result.get("ok"):
            continue
        name = str(result.get("name") or "")
        if not name.startswith(("product_search", "search")):
            continue
        args = result.get("args") or {}
        query = str(args.get("query") or "").strip()
        if not query:
            continue
        data = result.get("data")
        count = 0
        if isinstance(data, dict):
            for key in ("products", "items", "list"):
                val = data.get(key)
                if isinstance(val, list):
                    count = len(val)
                    break
        elif isinstance(data, list):
            count = len(data)
        # 同 query 多次调用取最大召回数（不是累加——避免 filters 不同时重复计数）
        if query in recall:
            recall[query] = max(recall[query], count)
        else:
            recall[query] = count

    queries = list(recall.keys())
    empty = [q for q, c in recall.items() if c == 0]
    total = sum(recall.values())
    return {
        "queries": queries,
        "recall_counts": recall,
        "empty_queries": empty,
        "total_products": total,
    }


def _render_digest_block(digest: dict[str, Any], related_queries: list[str] | None = None) -> str:
    """把 digest 渲染成 prompt 文本块，注入每步 step_prompt。

    related_queries 不为空时，只展示与本步 search_queries 有 substring 关联的 query 召回数——
    避免前面品类的召回结果（如「太阳帽 0件」）把本步带偏去补搜。
    """
    if not digest or not digest.get("queries"):
        return ""
    # 过滤：只保留与本步 search_queries 相关的 query
    if related_queries:
        related_norm = [q.strip().lower() for q in related_queries if q and q.strip()]
        filtered_queries = []
        for q in digest["queries"]:
            q_norm = (q or "").lower()
            if any(rq in q_norm or q_norm in rq for rq in related_norm):
                filtered_queries.append(q)
        if not filtered_queries:
            # 本步 search_queries 还没被搜过 → 展示「尚未搜索」提示
            lines = ["【本步应搜关键词检索状态】"]
            for rq in related_queries:
                lines.append(f"- {rq}: 尚未搜索")
            lines.append("\n请按以上关键词搜索，不要搜其他品类。")
            return "\n".join(lines)
    else:
        filtered_queries = digest["queries"]

    lines = ["【前面步骤的检索结果摘要】"]
    for q in filtered_queries:
        count = digest["recall_counts"].get(q, 0)
        marker = "0件" if count == 0 else f"{count}件"
        lines.append(f"- {q}: {marker}")
    lines.append("\n不要重复搜已召回 ≥1 件的 query；只搜本步目标品类。")
    return "\n".join(lines)


def _render_cards_seed_block(cards: list[dict[str, Any]]) -> str:
    """把最终卡片列表渲染成「喂给汇总 LLM」的块。

    与用户即将看到的卡片完全同源同顺序——LLM 基于这些写推荐语，
    保证它说的每件商品、每个价格都在卡片里。
    """
    if not cards:
        return ""
    lines = []
    for c in cards:
        sku_id = c.get("sku_id", "?")
        title = str(c.get("title", ""))[:60]
        price = c.get("price_yuan") or c.get("price") or ""
        price_part = f" ¥{price}" if price else ""
        mode_part = "（外链）" if c.get("purchase_mode") == "redirect" else ""
        lines.append(f"- sku_id={sku_id} {title}{price_part}{mode_part}")
    return (
        "【最终商品卡片】以下为本轮将展示给用户的商品（共 {} 件，与下方卡片同源同序）：\n"
        .format(len(cards))
        + "\n".join(lines)
        + "\n\n请基于以上商品写推荐总结：只引用上述商品，价格/标题必须与上述一致，"
        "禁止提及列表外的商品，禁止编造价格。"
    )

_PLAN_SYSTEM = (
    "你是任务规划器。根据用户请求与可用能力，输出 2-6 个执行步骤。"
    "不要回答用户问题，不要输出 Markdown。"
    '只输出 JSON：{"steps":[{"title":"步骤描述","tool":"可选工具名","search_queries":["这一步打算搜的query1","query2"]}]}，不要解释。'
    "search_queries 是这一步打算调用 product_search 的具体 query 列表"
    "（可能是品类词、品牌+品类、颜色+品类，任意组合，不要假设是品类标签）。"
    "汇总步骤的 search_queries 留空数组 []。"
    "只有用户明确要求“加入购物车/加购/下单/支付/退款”时，才允许规划 "
    "cart_add、checkout、pay、refund 等写操作；"
    "如果用户只是要购买清单、准备清单或商品推荐，只规划查询和汇总，禁止规划 cart_add。"
    "搜索步骤：每个品类用一次精确 product_search（例如「查冲锋衣」「查登山鞋」分别一步），"
    "不要用泛词「户外装备清单」这类宽泛 query 强行合并——召回差。"
    "但同一品类不要重复规划（例如不要「查冲锋衣」「查品牌冲锋衣」两步），"
    "规划时去重同类搜索。"
    "【硬约束】搜索类步骤最多 4 个。"
    "如果用户列出的物品超过 4 类，必须合并相近品类到一步里搜索"
    "（例如「防晒用品」一步同时搜防晒霜/太阳帽/太阳镜，「药品」一步同时搜肠胃药/感冒药/创可贴），"
    "不要为每个小物品单独规划一步。最后一步永远是「汇总推荐清单」。"
)


def _extract_json(text: str) -> dict[str, Any]:
    """从模型输出里找第一个可解析的 JSON 对象（允许前后有解释文字）。"""
    decoder = json.JSONDecoder()
    for idx, char in enumerate(text or ""):
        if char != "{":
            continue
        try:
            data, _ = decoder.raw_decode(text[idx:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return {}


@dataclass
class PlanStep:
    key: str
    title: str
    tool: str | None = None
    status: str = "pending"  # pending | running | done | failed | skipped
    output: str = ""
    # 这一步打算搜的 query 列表（可能是品类词、品牌+品类、颜色+品类，不假设是品类标签）。
    # 用于 L0 规则 replan 的「品类覆盖」判断：粗略匹配 digest["queries"]，
    # 匹配不上时保守不跳过（宁可多搜，不漏品类）。
    search_queries: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "tool": self.tool,
            "status": self.status,
            "search_queries": self.search_queries,
        }


@dataclass
class PlanBudget:
    max_steps: int = 8
    max_replans: int = 2
    replans: int = 0
    steps_done: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_steps": self.max_steps,
            "max_replans": self.max_replans,
            "replans": self.replans,
            "steps_done": self.steps_done,
        }


def parse_steps(text: str) -> list[PlanStep]:
    data = _extract_json(text or "")
    raw: list[Any] = data.get("steps") or []
    if not isinstance(raw, list):
        raw = []
    steps: list[PlanStep] = []
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            steps.append(PlanStep(key=f"s{idx}", title=item.strip()))
        elif isinstance(item, dict) and item.get("title"):
            sq = item.get("search_queries") or item.get("categories") or []
            if not isinstance(sq, list):
                sq = []
            steps.append(PlanStep(
                key=f"s{idx}",
                title=str(item["title"]),
                tool=item.get("tool"),
                search_queries=[str(x) for x in sq if x],
            ))
    return steps


class PlanRunner:
    name = "plan_execute"

    def __init__(
        self,
        llm: Any,
        pipeline: ToolPipeline,
        prepare: Any = None,
        store: Any = None,
        gate: Any = None,
        approve_tools: tuple[str, ...] = ("pay", "checkout", "refund"),
        max_steps: int = 8,
        max_replans: int = 2,
        step_max_turns: int = 4,
        plan_timeout: float = 30.0,
        plan_llm: Any = None,
        persist_trace: Any = None,
    ) -> None:
        self.llm = llm
        # 规划可以用更便宜/关掉 thinking 的模型；步骤执行仍用主模型
        self.plan_llm = plan_llm or llm
        self.pipeline = pipeline
        self.prepare = prepare
        self.store = store
        self.gate = gate
        self.approve_tools = approve_tools
        self.max_steps = max_steps
        self.max_replans = max_replans
        self.step_max_turns = step_max_turns
        # 规划是阻塞式调用：不设上限时模型可能长篇回答，用户要等 1-2 分钟
        self.plan_timeout = float(plan_timeout)
        self.persist_trace = persist_trace

    # ---------- 对外入口 ----------
    async def run(self, ctx: ExecutionContext, state: RunState) -> AsyncIterator[AgentEvent]:
        try:
            steps = await self._plan(ctx, state)
        except Exception as exc:
            yield ErrorEvent(code="plan_failed", message=str(exc))
            yield Done(reason="error")
            return

        if not steps:
            # 规划失败：退回单步执行，至少把用户请求处理掉
            logger.warning("[plan] 规划结果为空，退回单步执行")
            steps = [PlanStep(key="s0", title=state.user_text or "处理用户请求")]

        budget = PlanBudget(max_steps=self.max_steps, max_replans=self.max_replans)
        steps = steps[: budget.max_steps]
        # 规划结果打一行：排查"为什么只做了 2 步 / 为什么没走工具"时最有用
        logger.info(
            "[plan] run=%s 生成 %d 步: %s",
            ctx.run_id, len(steps),
            " | ".join(f"{i + 1}.{s.title}" + (f"[{s.tool}]" if s.tool else "") for i, s in enumerate(steps)),
        )
        await self._save_task(ctx, "running", steps, budget)
        yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="created")

        async for event in self._execute(ctx, state, steps, budget):
            yield event

    async def resume(self, ctx: ExecutionContext, run_id: str) -> AsyncIterator[AgentEvent]:
        """从已存计划继续：已完成步骤跳过，暂停点若已批准则继续。"""
        if self.store is None or not hasattr(self.store, "load_task"):
            yield ErrorEvent(code="resume_unavailable", message="当前存储不支持任务续跑")
            yield Done(reason="error")
            return

        task = await self.store.load_task(run_id)
        if not task:
            yield ErrorEvent(code="run_not_found", message=f"找不到运行记录 {run_id}")
            yield Done(reason="error")
            return

        plan = task.get("plan") or {}
        steps = [
            PlanStep(
                key=s.get("step_key") or f"s{s.get('idx', 0)}",
                title=s.get("title") or "",
                status=s.get("status") or "pending",
                output=(s.get("output") or {}).get("text", "") if isinstance(s.get("output"), dict) else "",
            )
            for s in task.get("steps") or []
        ]
        budget_raw = task.get("budget") or {}
        budget = PlanBudget(
            max_steps=budget_raw.get("max_steps", self.max_steps),
            max_replans=budget_raw.get("max_replans", self.max_replans),
            replans=budget_raw.get("replans", 0),
            steps_done=budget_raw.get("steps_done", 0),
        )
        state = RunState(messages=[], user_text=plan.get("user_text", ""), extra={"resumed": True})
        yield Plan(run_id=run_id, steps=[s.to_dict() for s in steps], status="running")
        async for event in self._execute(ctx, state, steps, budget):
            yield event

    # ---------- 规划 ----------
    def _messages_with_history(self, prompt: str, state: RunState) -> list[Any]:
        """把本轮指令合并进已有系统提示，并保留历史消息。

        ShopAgent 传入的 state.messages 已含历史与当前用户消息；PlanRunner 之前
        只拿 user_text，导致「上面的清单」这类指代在规划和执行时全部丢失。
        """
        messages = list(state.messages or [])
        if messages and isinstance(messages[0], SystemMessage):
            messages[0] = SystemMessage(content=f"{prompt}\n\n{messages[0].content}")
        else:
            messages.insert(0, SystemMessage(content=prompt))
        if len(messages) == 1:  # resume / 无历史时至少给一条用户消息
            messages.append(HumanMessage(content=state.user_text or "继续"))
        return messages

    def _plan_messages(self, prompt: str, state: RunState) -> list[Any]:
        """规划带规划指令、技能摘要和对话历史，不带运行时技能正文。

        技能正文里可能有「必须输出 Markdown 表格」这类回答格式要求，
        带进规划会让模型直接回答用户问题，规划结果就不是 JSON。
        """
        history = [m for m in (state.messages or []) if not isinstance(m, SystemMessage)]
        brief = str(state.extra.get("skill_brief") or "").strip()
        content = f"{prompt}\n\n{brief}" if brief else prompt
        messages: list[Any] = [SystemMessage(content=content), *history]
        if not history:
            messages.append(HumanMessage(content=state.user_text or "继续"))
        return messages

    async def _plan(self, ctx: ExecutionContext, state: RunState) -> list[PlanStep]:
        tools_hint = "、".join(self.pipeline.toolset.names[:20]) or "（无可用工具）"
        prompt = f"{_PLAN_SYSTEM}\n可用工具：{tools_hint}"
        messages = self._plan_messages(prompt, state)
        started = time.monotonic()
        logger.info(
            "[plan] run=%s 规划请求 工具=%d 消息=%d",
            ctx.run_id, len(self.pipeline.toolset), len(messages),
        )
        try:
            if self.gate is None:
                response = await asyncio.wait_for(
                    self.plan_llm.ainvoke(messages), timeout=self.plan_timeout
                )
            else:
                async with self.gate.llm():
                    response = await asyncio.wait_for(
                        self.plan_llm.ainvoke(messages), timeout=self.plan_timeout
                    )
        except asyncio.TimeoutError:
            logger.warning(
                "[plan] run=%s 规划超时 %.0fs，退回单步执行",
                ctx.run_id, self.plan_timeout,
            )
            return []

        raw = response.content if isinstance(response.content, str) else str(response.content)
        steps = parse_steps(raw)
        logger.info(
            "[plan] run=%s 规划完成 耗时=%dms 输出=%d字 步骤=%d",
            ctx.run_id, int((time.monotonic() - started) * 1000), len(raw), len(steps),
        )
        if not steps:
            logger.warning(
                "[plan] run=%s 规划未解析出步骤 raw=%s",
                ctx.run_id, raw[:300].replace("\n", " "),
            )
        return steps

    # ---------- 执行 ----------
    async def _execute(
        self,
        ctx: ExecutionContext,
        state: RunState,
        steps: list[PlanStep],
        budget: PlanBudget,
    ) -> AsyncIterator[AgentEvent]:
        inner = LoopRunner(
            self.llm,
            self.pipeline,
            max_turns=self.step_max_turns,
            prepare=self.prepare,
            gate=self.gate,
            persist_trace=self.persist_trace,
        )
        # 各步骤共享工具结果：否则 after_run 拿不到 plan 里查到的商品，前端没有商品卡
        shared_results = state.extra.setdefault("tool_results", [])
        shared_usage = state.extra.setdefault("usage", {})
        plan_text = "\n".join(f"{i + 1}. {s.title}" for i, s in enumerate(steps))

        for idx, step in enumerate(steps):
            if step.status in ("done", "skipped"):
                continue

            if await self._cancel_requested(ctx):
                yield Task(run_id=ctx.run_id, status="cancelled")
                yield Done(reason="cancelled")
                return

            if step.tool and self._needs_approval(step.tool):
                async for event in self._pause_for_approval(ctx, step, steps):
                    yield event
                return

            step.status = "running"
            # 每个步骤一份新的工具调用预算；dedupe 仍跨步骤生效
            reset_counts = getattr(self.pipeline.policy, "reset_counts", None)
            if reset_counts is not None:
                reset_counts(ctx)
            await self._upsert_step(ctx, idx, step, status="running")
            logger.info(
                "[plan] run=%s 步骤 %d/%d 开始: %s%s",
                ctx.run_id, idx + 1, len(steps), step.title,
                f"（工具={step.tool}）" if step.tool else "",
            )
            yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="running")

            done_summary = "\n".join(
                f"- {s.title}：{s.output[:120]}" for s in steps if s.status == "done" and s.output
            )
            tool_hint = f"本步建议工具：{step.tool}\n" if step.tool else ""

            is_last_step = (idx == len(steps) - 1)

            # shared_digest：所有 query 的召回数摘要（含 total_products 给 L0 规则 replan 用）
            digest = _build_digest(shared_results) if not is_last_step else {"total_products": 0}

            # 商品信息分三种注入：
            # - 最后一步（汇总）：最终卡片种子（与用户即将看到的卡片同源同序）
            # - 中间步骤：digest_block（所有 query 召回数摘要）+ index_block（本步相关商品索引）
            info_block = ""
            if is_last_step:
                provider = ctx.scratch.get("product_cards_provider")
                cards = provider(shared_results) if callable(provider) else []
                info_block = _render_cards_seed_block(cards)
                if info_block:
                    logger.info(
                        "[plan] run=%s 汇总步骤喂入最终卡片 %d 件", ctx.run_id, len(cards)
                    )
            else:
                # B 方案：索引只保留与本步 search_queries 相关的 query 组，
                # 避免前面品类的召回结果（如「太阳帽 0 件 ❌」）把本步带偏
                product_index = _extract_product_index(shared_results, related_queries=step.search_queries)
                index_block = _render_product_index_block(product_index)
                # 同时注入 digest_block（所有 query 的召回数摘要）——
                # 让模型知道"前面搜过哪些 query、各召回几件"，不重复搜。
                # 但只展示与本步 search_queries 相关的 query——
                # 避免前面品类的召回结果（如「太阳帽 0件」）把本步带偏去补搜。
                digest_block = _render_digest_block(digest, related_queries=step.search_queries)
                info_parts = [b for b in (digest_block, index_block) if b]
                info_block = "\n\n".join(info_parts)

            info_part = f"\n\n{info_block}" if info_block else ""

            # plan_text 只在最后一步（汇总）展示完整计划；
            # 中间步骤只给「当前步骤」一句话 + 已完成摘要，不暴露后续步骤标题，
            # 否则模型看到 plan_text 里的后续步骤就忍不住提前搜（步骤 1 劫持全局）
            if is_last_step:
                plan_line = f"整体计划：\n{plan_text}\n\n"
            else:
                plan_line = ""

            if is_last_step:
                step_prompt = (
                    f"{plan_line}"
                    f"当前步骤（{idx + 1}/{len(steps)}）：{step.title}\n"
                    f"{tool_hint}"
                    f"已完成步骤结果：\n{done_summary or '（无）'}\n"
                    f"{info_part}\n\n"
                    "这是最后一步：基于以上最终商品卡片写推荐总结给用户。"
                    "只引用上述卡片里的商品，价格/标题必须与卡片一致。"
                )
            else:
                # 中间步骤：把规划器输出的 search_queries 显式注入 step_prompt。
                # 否则模型只看到 step.title（宽泛标题），自由发挥跨品类搜（驱蚊/肠胃药）。
                search_hint = ""
                if step.search_queries:
                    search_hint = (
                        f"本步应搜关键词：{'、'.join(step.search_queries)}\n"
                        "严格只搜以上关键词，禁止搜其他任何品类"
                        "（包括后续步骤要查的，它们有自己的步骤）。\n"
                    )
                step_prompt = (
                    f"{plan_line}"
                    f"当前步骤（{idx + 1}/{len(steps)}）：{step.title}\n"
                    f"{search_hint}"
                    f"{tool_hint}"
                    f"已完成步骤结果：\n{done_summary or '（无）'}\n"
                    f"{info_part}\n\n"
                    "严格只完成当前步骤：只搜索上述【当前步骤】的品类，"
                    "禁止搜索其他任何品类（包括后续步骤要查的，它们有自己的步骤）。"
                    "参考上面的检索结果摘要：不要重复搜已召回 ≥1 件的 query；"
                    "召回 0 条的 query 可换相近词重试一次，仍 0 条就跳过该品类。"
                    "本步是检索环节，不要输出面向用户的推荐语，"
                    "完成后用一句话简要说明本步查到了什么（如「查到冲锋衣 N 件」）即可。"
                )
            # --- 调试日志：打印本步 step_prompt 精简版，方便对比实际发给 LLM 的内容 ---
            _prompt_preview = step_prompt[:600].replace("\n", " ⏎ ")
            logger.info(
                "[plan] run=%s 步骤 %d/%d prompt预览(%s): %s%s",
                ctx.run_id,
                idx + 1,
                len(steps),
                "汇总" if is_last_step else "检索",
                _prompt_preview,
                "..." if len(step_prompt) > 600 else "",
            )
            step_extra: dict[str, Any] = {
                "tool_results": shared_results,
                "usage": shared_usage,
            }
            if is_last_step:
                # 汇总步骤：禁止调用任何工具——只基于卡片种子写总结。
                # 否则模型无视 prompt，又调 product_search 污染 shared_results。
                step_extra["toolset"] = self.pipeline.toolset.filter(include=[])
                logger.info("[plan] run=%s 汇总步骤已禁用工具集", ctx.run_id)
            elif step.tool:
                step_toolset = self.pipeline.toolset.filter(include=[step.tool])
                if len(step_toolset):
                    # 计划里写了工具就收窄到该工具，避免“步骤说 product_search、实际调 guide_search”
                    step_extra["toolset"] = step_toolset
                else:
                    logger.warning("[plan] 步骤工具不存在，沿用全量工具: %s", step.tool)
            step_state = RunState(
                messages=self._messages_with_history(step_prompt, state),
                user_text=state.user_text,
                extra=step_extra,
            )

            text_parts: list[str] = []
            failed = False
            # 执行前记录 shared_results 长度，执行后给本轮新增的 result 补 step_title
            # 这样 build_product_cards 能按 step.title 粗聚合商品
            results_before = len(shared_results)
            async for event in inner.run(ctx, step_state):
                if isinstance(event, TextDelta):
                    text_parts.append(event.text)
                    # 中间步骤的文字只内部收集（作为 step.output 给后续步骤摘要），
                    # 不透传给用户——否则每步的推荐语都堆到回答里，和最终卡片不一致。
                    # 只有最后一步（汇总）的文字才是最终回答，流给用户。
                    if is_last_step:
                        yield event
                elif isinstance(event, ErrorEvent):
                    failed = True
                    yield event
                elif isinstance(event, BlockEvent):
                    yield event
                elif isinstance(event, Done):
                    if event.reason == "error":
                        failed = True
                    elif event.reason == "max_turns" and not text_parts:
                        # 只调工具、没产出任何文字：这一步实际没完成
                        failed = True

            step.output = "".join(text_parts)
            step.status = "failed" if failed else "done"
            # 给本轮新增的 tool_results 补 step_title——build_product_cards 按 step.title 分组用
            for r in shared_results[results_before:]:
                r["step_title"] = step.title
            logger.info(
                "[plan] run=%s 步骤 %d/%d 结束: %s 输出=%d 字",
                ctx.run_id, idx + 1, len(steps), step.status, len(step.output),
            )
            budget.steps_done += 1
            await self._upsert_step(ctx, idx, step, status=step.status)

            yield Task(
                run_id=ctx.run_id,
                status=step.status,
                progress=(idx + 1) / max(1, len(steps)),
                detail={"step": step.title},
            )

            if failed:
                async for event in self._maybe_replan(ctx, state, steps, idx, budget):
                    yield event
                return

            # L0 规则 replan（0 次额外 LLM 调用）：
            # 已搜到 ≥10 件商品 + 剩余步骤的 search_queries 都被覆盖时，
            # 才跳过剩余搜索步骤，直接进汇总。
            # 保守策略：search_queries 对不上 / 为空 → 不跳过（宁可多搜，不漏品类）。
            if not failed and not is_last_step:
                digest = _build_digest(shared_results)
                # 12 件作为"够展示"的底线（卡片 limit=10，多品类留余量）
                if digest["total_products"] >= 12:
                    searched_queries_str = " ".join(digest["queries"])
                    skipped = 0
                    for later in steps[idx + 1:-1]:  # 跳过后续搜索步骤，保留最后一步汇总
                        if later.status in ("done", "skipped"):
                            continue
                        # 判断这一步的 search_queries 是否被前面的检索覆盖
                        sq_list = later.search_queries or []
                        if not sq_list:
                            # 模型没输出 search_queries → 保守不跳过
                            logger.info(
                                "[plan] run=%s 步骤「%s」无 search_queries，保守不跳过",
                                ctx.run_id, later.title,
                            )
                            continue
                        # 粗略匹配：任一 search_query 在已搜 query 里出现 → 算覆盖
                        covered = any(sq in searched_queries_str for sq in sq_list)
                        if not covered:
                            logger.info(
                                "[plan] run=%s 步骤「%s」的 search_queries=%s 未被覆盖，保守不跳过",
                                ctx.run_id, later.title, sq_list,
                            )
                            continue
                        later.status = "skipped"
                        later.output = (
                            f"该步骤 search_queries {sq_list} 已被前面检索覆盖，"
                            f"商品总数 {digest['total_products']} 件，跳过直接汇总"
                        )
                        skipped += 1
                    if skipped:
                        logger.info(
                            "[plan] run=%s 已搜到 %d 件商品，跳过 %d 个已覆盖的剩余步骤，进汇总",
                            ctx.run_id, digest["total_products"], skipped,
                        )

        await self._save_task(ctx, "done", steps, budget)
        yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="done")
        yield Done(reason="stop")

    async def _maybe_replan(
        self,
        ctx: ExecutionContext,
        state: RunState,
        steps: list[PlanStep],
        failed_idx: int,
        budget: PlanBudget,
    ) -> AsyncIterator[AgentEvent]:
        if budget.replans >= budget.max_replans:
            await self._save_task(ctx, "failed", steps, budget)
            yield Task(run_id=ctx.run_id, status="failed", detail={"step": steps[failed_idx].title})
            yield Done(reason="error")
            return

        budget.replans += 1
        # 重规划时清掉 dedupe，否则重试的步骤连相同查询都发不出去
        reset_counts = getattr(self.pipeline.policy, "reset_counts", None)
        if reset_counts is not None:
            reset_counts(ctx, clear_seen=True)
        remaining = [s for s in steps if s.status not in ("done", "skipped")]
        yield Task(
            run_id=ctx.run_id,
            status="replanning",
            detail={"replans": budget.replans, "failed_step": steps[failed_idx].title},
        )
        async for event in self._execute(ctx, state, remaining, budget):
            yield event

    # ---------- 审批 ----------
    def _needs_approval(self, tool: str) -> bool:
        return any(tool == t or tool.startswith(f"{t}_") for t in self.approve_tools)

    async def _pause_for_approval(
        self, ctx: ExecutionContext, step: PlanStep, steps: list[PlanStep]
    ) -> AsyncIterator[AgentEvent]:
        approval_id = f"{ctx.run_id}:{step.key}"
        payload = {"step_key": step.key, "tool": step.tool, "title": step.title}
        if self.store is not None and hasattr(self.store, "save_approval"):
            await self.store.save_approval(
                approval_id, ctx.run_id, kind="tool", title=f"确认执行：{step.title}", payload=payload
            )
        await self._save_task(ctx, "paused", steps, PlanBudget())

        yield Approval(
            approval_id=approval_id,
            kind="tool",
            title=f"确认执行：{step.title}",
            payload=payload,
        )
        yield BlockEvent(
            block=Block(kind="card", card_type="approval", data={"approval_id": approval_id, **payload})
        )
        yield Plan(run_id=ctx.run_id, steps=[s.to_dict() for s in steps], status="paused")
        yield Done(reason="paused")

    # ---------- 存储 / 取消 ----------
    async def _save_task(self, ctx: ExecutionContext, status: str, steps: list[PlanStep], budget: PlanBudget) -> None:
        if self.store is None or not hasattr(self.store, "save_task"):
            return
        plan = {
            "user_text": self._user_text_of(ctx),
            "steps": [s.to_dict() for s in steps],
        }
        await self.store.save_task(ctx.run_id, ctx.session_id, status=status, plan=plan, budget=budget.to_dict())

    async def _upsert_step(self, ctx: ExecutionContext, idx: int, step: PlanStep, status: str) -> None:
        if self.store is None or not hasattr(self.store, "upsert_step"):
            return
        await self.store.upsert_step(
            ctx.run_id, step.key, idx=idx, title=step.title, status=status,
            output={"text": step.output} if step.output else None,
        )

    async def _cancel_requested(self, ctx: ExecutionContext) -> bool:
        turn_bus = ctx.scratch.get("turn_bus")
        if turn_bus is None:
            return False
        try:
            return await turn_bus.is_cancelled(ctx.session_id)
        except Exception:
            return False

    def _user_text_of(self, ctx: ExecutionContext) -> str:
        return str(ctx.scratch.get("user_text") or "")
