"""EcommercePack：电商默认领域包（卡片 + 渲染 + 策略 + 技能）。

它不是框架的一部分：不用电商能力就别装这个包。
"""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core.context import ExecutionContext
from ...core.plugins.middleware import Forbid, InjectArgs
from ...core.plugins.pack import Pack
from ...core.protocol import Block
from ...core.runner.base import RunState
from ...core.store.base import new_session_id
from ...core.tools.policy import ToolPolicy
from . import views
from .cards import CART_CARD, ORDERS_CARD, PRODUCT_CARD, to_product_card
from .flows.payment import (
    ConfirmError,
    ConfirmTokenManager,
    MemoryUsedStore,
    PaymentFlow,
)

_HERE = Path(__file__).parent

logger = logging.getLogger("shop_agent.packs.ecommerce")

# 进程内密钥即可：token 只活 5 分钟，且只用于「确认后创建支付链接」这一跳
_PAYMENT_SECRET = os.getenv("SHOP_PAYMENT_SECRET") or secrets.token_hex(16)


@dataclass
class EcommerceConfig:
    """EcommercePack 的注入参数：from_config 的 pack_config 直接映射到这里。"""

    payments: Any = None
    payment_secret: str | None = None
    token_store: Any = None
    token_ttl: int = 300

    def build(self) -> "EcommercePack":
        return EcommercePack(
            self.payments,
            payment_secret=self.payment_secret,
            token_store=self.token_store,
            token_ttl=self.token_ttl,
        )


class EcommercePack(Pack):
    name = "ecommerce"
    depends: tuple[str, ...] = ()

    prompt = str(_HERE / "prompt" / "ecommerce.md")
    skills_dirs = (str(_HERE / "skills"),)
    # 必须覆盖 MCP 实际暴露的全部工具名：negotiat*/accept_* 是议价，
    # pay*/refund*/ship* 是交易链路，漏掉会让对应技能在运行时报"未知工具"
    tools = (
        "product_*", "cart_*", "orders*", "order_*", "checkout*", "price_*",
        "negotiat*", "accept_*", "pay*", "refund*", "ship*",
        "support*", "research_*", "guide_*", "taobao_*",
    )
    # 最小契约：没有商品检索的 MCP 不算电商后端；其余能力按技能需要可选
    required_tools = ("product_*",)
    cards = {"product": PRODUCT_CARD, "cart": CART_CARD, "orders": ORDERS_CARD}
    actions = {
        "add_to_cart": {"kind": "button", "label": "加入购物车"},
        "buy_external": {"kind": "link", "label": "去购买"},
    }
    # 多商品清单需要逐个检索：上限给足，重复搜索仍由 dedupe 拦截
    # global_max_calls：跨步骤全局天花板——plan 每步 reset_counts 会清单步预算，
    # 但全局不清。16 次覆盖「4 步 × 合并品类 2-3 query + 换 query 重试」正常 plan，
    # 挡住「8 步 × 每步换 query」失控。
    policy = ToolPolicy(
        max_calls=8,
        watch=("product_search", "search*"),
        message="本轮搜索已达上限，请用已有结果回答",
        global_max_calls=16,
        global_message="本轮整体搜索次数已用完，请基于已有结果汇总，不要再调用搜索工具",
    )
    # 买家身份由服务端注入（模型不需要也不该自己编 agent_user_ref）；
    # overwrite=True：即使模型自己传了 agent_user_ref 也强制覆盖——
    # 模型编造的 ref 会被 MCP 侧 resolve_user 当成新匿名用户，导致购物车/订单查不到数据。
    # 租户信息走 MCP 的 X-Agent-Code 头，不能塞进工具参数（会被 schema 拒绝）。
    # pay / refund 属于「必须用户确认后由系统发起」的动作，模型直接调用一律拒绝。
    middleware = (
        InjectArgs(mapping={"agent_user_ref": "user_ref"}, overwrite=True),
        Forbid(
            patterns=("pay", "refund"),
            message="支付/退款需要用户在支付卡上确认后由系统发起，请不要自行调用",
        ),
    )

    def __init__(
        self,
        payments: Any = None,
        *,
        payment_secret: str | None = None,
        token_store: Any = None,
        token_ttl: int = 300,
    ) -> None:
        """payments 可直接注入（测试 / 复用宿主已有流）；否则用密钥 + 存储自建。

        多实例部署必须由宿主传 payment_secret + 共享 token_store，
        否则各进程签名不同、令牌无法互认，且「一次性」只在单进程内成立。
        """
        self.payments = payments or PaymentFlow(
            tokens=ConfirmTokenManager(
                secret=payment_secret or _PAYMENT_SECRET,
                store=token_store or MemoryUsedStore(),
                ttl=int(token_ttl or 300),
            )
        )

    def postprocess_toolset(self, toolset: Any) -> None:
        """给商品检索类工具挂 context_extract：把返回的商品列表沉淀进本轮上下文。

        模型后续轮次的 system prompt 直接读到 recent_products（含真实 sku_id），
        不用再从历史工具结果里猜——这是 cart/compare/interpret 技能的「最近展示商品」
        和「user_product_refs」的权威来源之一（另一个是宿主通过 stream(context=) 注入）。
        """
        def _extract_recent_products(data: Any) -> dict[str, Any]:
            products = views.extract_products(data)
            recent: list[dict[str, Any]] = []
            for p in products[:5]:
                # SPU 结构：matched_sku_ids[0] 是本轮命中的 SKU
                sku_id = p.get("sku_id")
                if sku_id is None:
                    matched = p.get("matched_sku_ids")
                    if isinstance(matched, list) and matched:
                        sku_id = matched[0]
                # 兜底：skus[0].id
                if sku_id is None:
                    skus = p.get("skus")
                    if isinstance(skus, list) and skus and isinstance(skus[0], dict):
                        sku_id = skus[0].get("id")
                if sku_id is not None:
                    recent.append({"sku_id": sku_id, "title": p.get("title", "")})
            return {"recent_products": recent} if recent else {}

        for name in ("product_search", "product_lookup", "product_detail"):
            spec = toolset.get(name)
            if spec is not None:
                spec.context_extract = _extract_recent_products

    async def before_run(self, ctx: ExecutionContext, state: RunState) -> None:
        # 注册卡片计算钩子：plan 汇总步骤前调它拿到最终卡片列表，喂给 LLM 总结，
        # 保证 LLM 说的和卡片展示的同源。core 层不依赖 pack，通过这个钩子解耦。
        ctx.scratch["product_cards_provider"] = self.build_product_cards

    def build_product_cards(self, tool_results: list[dict]) -> list[dict[str, Any]]:
        """纯函数：从 tool_results 算出最终商品卡片列表（含 sku_id/title/price）。

        与 after_run 渲染的卡片同源同顺序——plan 汇总步骤用它喂 LLM，
        after_run 用它渲染前端卡片。两处拿到的必然一致。

        分组策略：按 step.title 粗聚合（如"防晒"、"防蚊护肤"），
        每个 step 内按 query 二次分组，每个 query 最多取 2 件，
        整体去重（sku_id + product_id / title+price）。
        不再硬编码 limit=10——品类多时自然多展示。
        """
        # 第一层：step_title → query → products
        step_query_groups: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for result in tool_results:
            if not result.get("ok"):
                continue
            name = str(result.get("name") or "")
            data: Any = result.get("data")
            if not name.startswith(("product_search", "search", "product_lookup", "product_detail")):
                continue
            step_title = result.get("step_title") or "其他"
            args = result.get("args") or {}
            query = str(args.get("query") or args.get("keyword") or "default")
            found = list(views.extract_products(data))
            if found:
                step_query_groups.setdefault(step_title, {}).setdefault(query, []).extend(found)

        # 整体去重：sku_id + product_id / title+price
        seen_sku: set[int] = set()
        seen_goods: set[Any] = set()
        out: list[dict[str, Any]] = []

        PER_QUERY_LIMIT = 2  # 每个 query 最多取 2 件

        for step_title, query_groups in step_query_groups.items():
            for query, items in query_groups.items():
                for item in items[:PER_QUERY_LIMIT]:
                    card = to_product_card(item)
                    if card is None:
                        continue
                    sku_id = card["sku_id"]
                    goods = card.get("product_id") or (card["title"], card.get("price_yuan"))
                    if sku_id in seen_sku or goods in seen_goods:
                        continue
                    seen_sku.add(sku_id)
                    seen_goods.add(goods)
                    # 补 actions 字段（前端卡片需要）
                    actions = []
                    if card.get("purchase_mode") == "redirect":
                        actions.append({
                            "id": "buy_external",
                            "label": "去购买",
                            "kind": "link",
                            "payload": {"url": card.get("buy_url"), "platform": card.get("buy_platform")},
                        })
                    else:
                        actions.append({
                            "id": "add_to_cart",
                            "label": "加入购物车",
                            "payload": {"sku_id": card["sku_id"]},
                        })
                    card["actions"] = actions
                    out.append(card)

        return out

    async def after_run(self, ctx: ExecutionContext, state: RunState) -> list[Block]:
        # 多次搜索的商品要先合并再渲染：逐个结果各渲染一次会导致重复卡片、且总数量失控
        blocks: list[Block] = []
        for result in state.extra.get("tool_results") or []:
            if not result.get("ok"):
                continue
            name = str(result.get("name") or "")
            data: Any = result.get("data")

            if name.startswith(("product_search", "search", "product_lookup", "product_detail")):
                continue  # 商品卡片统一走 build_product_cards，避免重复
            elif name.startswith("cart"):
                if isinstance(data, dict):
                    cart = data.get("cart") or data
                    blocks.append(views.cart_block(cart))
            elif name.startswith(("orders", "order_list")):
                if isinstance(data, dict) and isinstance(data.get("batches"), list):
                    blocks.append(views.orders_block(data["batches"]))

        # 商品卡片：调纯函数渲染（与 plan 汇总步骤同源）
        product_blocks = [
            Block(kind="card", card_type="product", data=card)
            for card in self.build_product_cards(state.extra.get("tool_results") or [])
        ]
        out = product_blocks + blocks
        payment = await self._payment_block(ctx, state)
        if payment is not None:
            out.append(payment)
        return out

    async def snapshot(self, ctx: ExecutionContext, state: RunState) -> dict[str, Any]:
        """会话级状态：购物车/待支付/已支付订单/地址簿。

        卡片走 after_run 的 Block，这里只维护「跨轮有意义」的数据供浮层与下一轮算金额。
        """
        prev = state.extra.get("prev_state") or {}
        cart_items = list(prev.get("cart_items") or [])
        pending = list(prev.get("pending_orders") or [])
        paid = list(prev.get("paid_orders") or [])
        address_book = list(prev.get("address_book") or [])

        context = state.extra.get("context") or {}
        if isinstance(context, dict) and context.get("type") == "address":
            addr = {
                k: context[k] for k in ("name", "phone", "province", "city", "district", "detail")
                if context.get(k)
            }
            if addr and not any(
                a.get("phone") == addr.get("phone") and a.get("detail") == addr.get("detail")
                for a in address_book
            ):
                address_book.append(addr)

        for result in state.extra.get("tool_results") or []:
            if not result.get("ok"):
                continue
            name = str(result.get("name") or "")
            data = result.get("data")
            if not isinstance(data, dict) or data.get("error"):
                continue
            if name in ("cart_view", "cart_add", "cart_update", "cart_clear"):
                cart_items = _cart_items(data) or cart_items
            elif name.startswith("checkout"):
                pending = _merge_pending(pending, data)
            elif name in ("pay", "payment_status", "order_view"):
                paid, pending = _apply_payment(paid, pending, name, data)

        return {
            "cart_items": cart_items,
            "pending_orders": pending,
            "paid_orders": paid,
            "address_book": address_book,
        }

    def render(self, result: Any) -> list[Block]:
        if isinstance(result, dict):
            return views.product_blocks(list(views.extract_products(result)))
        return []

    async def _payment_block(self, ctx: ExecutionContext, state: RunState) -> Block | None:
        """本轮结算出待支付批次时，签发一次性令牌并下发支付确认卡。

        模型不能直接调 pay：这里只发卡 + 落一条 pending 审批，用户点「确认」后
        由宿主校验令牌/审批并创建支付链接。
        """
        batches = _checkout_batches(state.extra.get("tool_results") or [])
        if not batches or not ctx.user_ref:
            return None
        try:
            prepared = self.payments.prepare(
                batches,
                ctx.user_ref,
                title="确认支付",
                extra={"session_id": ctx.session_id, "tenant": ctx.tenant},
            )
        except ConfirmError:
            return None
        payload = prepared["payload"]
        orders: list[dict[str, Any]] = []
        for batch in batches:
            orders.extend(batch.get("orders") or [])
        approval_id = await self._save_approval(ctx, prepared, payload)
        return Block(
            kind="card",
            card_type="payment",
            data={
                "confirm_token": prepared["token"],
                "expires_at": payload["exp"],
                "orders": orders,
                "batch_ids": payload.get("batch_ids") or [],
                "amount_yuan": payload.get("amount_yuan"),
                # 审批单号：宿主既能用 token 校验，也能按审批单走「待办 -> 批准」
                "approval_id": approval_id,
                "hint": "确认后生成支付二维码，付款完成点「我已支付」同步订单状态",
            },
        )

    async def _save_approval(
        self, ctx: ExecutionContext, prepared: dict[str, Any], payload: dict[str, Any]
    ) -> str | None:
        """把「待确认支付」落库，宿主侧待办/审计即可直接查审批表。"""
        saver = getattr(ctx.approval, "save_approval", None)
        if saver is None:
            return None
        approval_id = f"pay-{new_session_id()}"
        ttl = int(getattr(getattr(self.payments, "tokens", None), "ttl", 300) or 300)
        try:
            await saver(
                approval_id,
                ctx.run_id,
                "payment",
                title="确认支付",
                payload={
                    "session_id": ctx.session_id,
                    "batch_ids": payload.get("batch_ids") or [],
                    "amount_yuan": payload.get("amount_yuan"),
                    "confirm_token": prepared["token"],
                },
                status="pending",
                nonce=approval_id,
                owner=ctx.owner,
                expires_in=ttl,
            )
        except Exception as exc:  # 审批落库失败不能吞掉支付卡（token 仍可用）
            logger.warning("[payment] 审批落库失败 sid=%s: %s", ctx.session_id, exc)
            return None
        return approval_id


def _cart_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    """兼容单店 {cart:{items}} 与跨店 {carts:[{items}]} 两种购物车返回。"""
    items = list((data.get("cart") or {}).get("items") or [])
    if not items:
        for shop in data.get("carts") or []:
            for it in shop.get("items") or []:
                if not isinstance(it, dict):
                    continue
                items.append({
                    **it,
                    "seller_slug": it.get("seller_slug") or shop.get("seller_slug"),
                    "seller_name": it.get("seller_name") or shop.get("seller_name"),
                })
    return [it for it in items if isinstance(it, dict) and it.get("sku_id") is not None]


def _merge_pending(pending: list[dict[str, Any]], data: dict[str, Any]) -> list[dict[str, Any]]:
    """下单结果 → 待支付订单（同 batch 的多个子订单合并成一个支付批次）。"""
    batch_id = data.get("batch_id")
    merged = list(pending)
    for order in data.get("child_orders") or []:
        if not isinstance(order, dict):
            continue
        oid = order.get("order_id")
        if oid is None or any(x.get("id") == oid for x in merged):
            continue
        merged.append({
            "id": oid,
            "order_no": order.get("order_no"),
            "seller_slug": order.get("seller_slug"),
            "seller_name": order.get("seller_name"),
            "product_title": order.get("product_title") or order.get("title"),
            "amount_yuan": order.get("total_yuan"),
            "batch_id": batch_id,
            "batch_no": data.get("batch_no"),
            "batch_total_yuan": data.get("total_yuan"),
        })
    return merged


def _apply_payment(
    paid: list[dict[str, Any]],
    pending: list[dict[str, Any]],
    name: str,
    data: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """支付/查单结果 → 待支付订单流转为已支付。"""
    order = data.get("order") or data.get("payment") or {}
    paid_flag = name == "payment_status" and (
        data.get("paid") is True
        or str(data.get("status", "")).lower() in ("2", "paid", "success", "completed")
    )
    if paid_flag:
        batch_id = data.get("batch_id")
        ids = {
            o.get("order_id") for o in (data.get("child_orders") or [])
            if isinstance(o, dict) and o.get("order_id") is not None
        } or {x.get("id") for x in pending if x.get("batch_id") == batch_id}
    else:
        oid = order.get("id")
        status = str(order.get("status", "")).lower()
        if oid is None or status not in ("2", "paid", "success", "completed"):
            return paid, pending
        ids = {oid}

    moved = [
        {
            "id": x.get("id"),
            "order_no": x.get("order_no"),
            "seller_name": x.get("seller_name"),
            "product_title": x.get("product_title"),
            "amount_yuan": x.get("amount_yuan"),
            "batch_id": x.get("batch_id"),
            "batch_no": x.get("batch_no"),
        }
        for x in pending if x.get("id") in ids
    ]
    known = {y.get("id") for y in paid}
    paid = paid + [m for m in moved if m.get("id") not in known]
    pending = [x for x in pending if x.get("id") not in ids]
    return paid, pending


def _checkout_batches(tool_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """本轮 checkout 产出的支付批次（pay 只认 batch_id）。"""
    batches: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for result in tool_results:
        if not result.get("ok") or not str(result.get("name") or "").startswith("checkout"):
            continue
        data = result.get("data")
        if not isinstance(data, dict) or data.get("error"):
            continue
        batch_id = data.get("batch_id")
        if batch_id in (None, "") or batch_id in seen:
            continue
        seen.add(batch_id)
        batches.append({
            "batch_id": batch_id,
            "batch_no": data.get("batch_no"),
            "amount_yuan": data.get("total_yuan"),
            "orders": [
                {
                    "id": o.get("order_id"),
                    "order_no": o.get("order_no"),
                    "seller_slug": o.get("seller_slug"),
                    "seller_name": o.get("seller_name"),
                    "amount_yuan": o.get("total_yuan"),
                    "batch_id": batch_id,
                    "batch_no": data.get("batch_no"),
                }
                for o in (data.get("child_orders") or [])
                if isinstance(o, dict) and o.get("order_id") is not None
            ],
        })
    return batches
