"""ShopAgent：唯一装配入口。

用法（L1 轻量）：
    agent = ShopAgent(llm={...}, tools=MCPToolSource(url=...))
    async for ev in agent.stream("s1", "帮我找 27 寸显示器"):
        print(ev)
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any, AsyncIterator

from .adapters.llm import build_llm
from .core.context import ExecutionContext
from .core.contextbuild.builder import ContextBuilder
from .core.contextbuild.history import HistoryWindow
from .core.contextbuild.prompt import PromptStack
from .core.gate import UpstreamGate
from .core.plugins.manager import PluginManager, ResolvedPlugins, build_pack
from .core.plugins.pack import ToolContractError
from .core.ports import Ports
from .core.protocol import (
    AgentEvent,
    BlockEvent,
    Done,
    Route,
    SessionStarted,
    StateEvent,
    TextDelta,
    to_wire,
)
from .core.runner.base import RunState
from .core.runner.executor import Executor
from .core.runner.loop import LoopRunner
from .core.runner.none import NoneRunner
from .core.runner.plan import PlanRunner
from .core.skills.registry import SkillRegistry
from .core.store import Message, make_store, new_session_id
from .core.tools.pipeline import ToolPipeline
from .core.tools.registry import ToolSet, build_toolset
from .core.turnbus import make_turn_bus

DEFAULT_SYSTEM = "你是一个乐于助人的智能助手。"

# 上一轮崩在半路时补的占位回答：让历史保持 user/assistant 交替，模型能看出中断
_INTERRUPTED = "（上一轮响应中断，未生成最终回答）"

# done.reason → 运行记录状态，便于崩溃/暂停/取消在库里区分
_RUN_STATUS = {
    "stop": "done",
    "paused": "paused",
    "cancelled": "cancelled",
    "error": "error",
    "max_turns": "max_turns",
}

logger = logging.getLogger("shop_agent.agent")


@dataclass
class Result:
    text: str
    blocks: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    session_id: str = ""


class ShopAgent:
    def __init__(
        self,
        llm: Any,
        tools: Any = None,
        store: Any = "memory",
        plan: str = "react",
        protocol: str = "text",
        plugins: list[Any] | None = None,
        ports: Ports | None = None,
        prompt: str | PromptStack | None = None,
        skills_dirs: list[str] | None = None,
        history_max_turns: int = 20,
        max_turns: int = 8,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        strict_skills: bool = False,
        gate: Any = None,
        turn_bus: Any = None,
        router: Any = None,
        trace_keep_turns: int = 4,
        tool_contract: str = "warn",
    ) -> None:
        self.llm = build_llm(llm)
        self.sources = [] if tools is None else (tools if isinstance(tools, list) else [tools])
        self.store = make_store(store) if isinstance(store, str) else store
        self.plan = plan
        self.protocol = protocol
        self.ports = ports or Ports()
        self.include = include
        self.exclude = exclude
        self.history_max_turns = history_max_turns
        self.max_turns = max_turns
        self.strict_skills = strict_skills

        self._extra_skill_dirs = list(skills_dirs or [])
        self._base_prompt = prompt
        self._resolved: ResolvedPlugins = PluginManager(plugins).resolve()
        self.gate = gate
        self.turn_bus = turn_bus
        # 可选路由器：plan="auto" 且未显式指定 plan 时用它决定范式；
        # 若它暴露 llm，规划阶段也复用这个控制面模型（可关 thinking / 限 token）
        self.router = router
        self.trace_keep_turns = trace_keep_turns
        # 工具契约：strict=缺工具直接装配失败；warn=只记错误日志；off=不检查
        self.tool_contract = tool_contract
        self._lock = asyncio.Lock()
        self._ready = False

    # ---------- 初始化 ----------
    @classmethod
    def from_config(cls, config: dict[str, Any], **overrides: Any) -> "ShopAgent":
        """用一份字典装配，宿主不必记住全部构造参数。

        支持的键：llm（必填）/ tools / store / plan / protocol / plugins /
        pack（内置领域包名，如 "ecommerce"）/ pack_config / ports / prompt /
        skills_dirs / history_max_turns / max_turns / include / exclude /
        strict_skills / concurrency（{llm, tool, search}）/ gate / turn_bus
        （实例或 "redis://..."）/ router（RouteDecision 路由器）/
        trace_keep_turns / tool_contract。

        约定：显式传 plugins 时忽略 pack；overrides 优先级高于 config。
        """
        cfg = {**config, **overrides}
        if not cfg.get("llm"):
            raise ValueError("from_config 需要 llm（模型 dict 或 ChatModel 实例）")

        plugins = cfg.get("plugins")
        if plugins is None and cfg.get("pack"):
            plugins = [build_pack(str(cfg["pack"]), cfg.get("pack_config") or {})]

        gate = cfg.get("gate")
        if gate is None and cfg.get("concurrency"):
            gate = UpstreamGate(**cfg["concurrency"])

        bus = cfg.get("turn_bus")
        if bus is None or isinstance(bus, str):
            spec = bus if isinstance(bus, str) else cfg.get("turn_bus_spec")
            bus = make_turn_bus(spec) if spec else None

        return cls(
            llm=cfg["llm"],
            tools=cfg.get("tools"),
            store=cfg.get("store") or "memory",
            plan=cfg.get("plan") or "react",
            protocol=cfg.get("protocol") or "text",
            plugins=plugins,
            ports=cfg.get("ports"),
            prompt=cfg.get("prompt"),
            skills_dirs=cfg.get("skills_dirs"),
            history_max_turns=int(cfg.get("history_max_turns") or 20),
            max_turns=int(cfg.get("max_turns") or 8),
            include=cfg.get("include"),
            exclude=cfg.get("exclude"),
            strict_skills=bool(cfg.get("strict_skills")),
            gate=gate,
            turn_bus=bus,
            router=cfg.get("router"),
            trace_keep_turns=int(cfg.get("trace_keep_turns") or 4),
            tool_contract=str(cfg.get("tool_contract") or "warn"),
        )

    async def setup(self) -> None:
        if self._ready:
            return
        async with self._lock:
            if self._ready:
                return

            include = list(self.include or []) + list(self._resolved.tools_include)
            toolset = await build_toolset(self.sources, include=include or None, exclude=self.exclude)
            self._check_tool_contract(toolset)
            # pack 后处理：给特定工具挂 context_extract（如 product_search 沉淀 recent_products）
            for pack in self._resolved.packs:
                hook = getattr(pack, "postprocess_toolset", None)
                if hook is not None:
                    try:
                        hook(toolset)
                    except Exception:  # pack 钩子失败不阻断装配
                        pass
            # 完整工具表：技能只能收窄「本轮」的工具，宿主/REST 永远用这一份
            self.base_toolset = toolset

            skill_dirs = list(self._extra_skill_dirs) + list(self._resolved.skill_dirs)
            self.skills = SkillRegistry.load(
                skill_dirs,
                available_tools=set(toolset.names),
                strict=self.strict_skills,
            )

            if isinstance(self._base_prompt, PromptStack):
                stack = self._base_prompt
            else:
                stack = PromptStack([self._base_prompt or DEFAULT_SYSTEM])
            for part in self._resolved.prompt_parts:
                stack.add(part)

            policy = self._resolved.policy
            middleware = list(self._resolved.middleware)
            self.pipeline = ToolPipeline(
                toolset=toolset,
                policy=policy,
                middleware=middleware,
                ledger=self.ports.ledger,
                gate=self.gate,
            )
            self.builder = ContextBuilder(
                prompt=stack,
                history=HistoryWindow(max_turns=self.history_max_turns),
                skills=self.skills,
                toolset=toolset,
            )
            loop = LoopRunner(
                self.llm, self.pipeline, max_turns=self.max_turns, gate=self.gate,
                persist_trace=self._persist_trace,
            )
            plan_store = self.store if hasattr(self.store, "save_task") else None
            self.executor = Executor(
                runners={
                    "none": NoneRunner(self.llm),
                    "react": loop,
                    "plan_execute": PlanRunner(
                        self.llm,
                        self.pipeline,
                        # Router 暴露的 llm 是控制面模型（可关 thinking）；没有则复用主模型
                        plan_llm=getattr(self.router, "llm", None) or self.llm,
                        store=plan_store,
                        gate=self.gate,
                        max_steps=max(4, self.max_turns * 2),
                        persist_trace=self._persist_trace,
                    ),
                },
                default=self.plan,
            )
            self._ready = True

    def _check_tool_contract(self, toolset: ToolSet) -> None:
        """校验各 pack 声明的必需工具。

        典型故障：MCP 工具改名或白名单 glob 写错，只有等模型调用时才 503；
        这里把问题提前到装配阶段（strict 直接失败，warn 只记 error）。
        """
        if self.tool_contract == "off":
            return
        missing: dict[str, list[str]] = {}
        for pack in self._resolved.packs:
            patterns = tuple(getattr(pack, "required_tools", ()) or ())
            absent = [p for p in patterns if not any(fnmatch(n, p) for n in toolset.names)]
            if absent:
                missing[getattr(pack, "name", "pack")] = absent
        if not missing:
            return
        detail = "; ".join(f"{name}: {', '.join(patterns)}" for name, patterns in missing.items())
        if self.tool_contract == "strict":
            raise ToolContractError(f"pack 缺少必需工具 -> {detail}")
        logger.error(
            "[contract] pack 缺少必需工具 -> %s（当前可用工具 %d 个）", detail, len(toolset.names)
        )

    async def aclose(self) -> None:
        """释放工具连接（MCP 会话池）与存储；进程退出时调用。"""
        for source in self.sources:
            closer = getattr(source, "aclose", None)
            if closer is not None:
                try:
                    await closer()
                except Exception as exc:  # 关闭失败不影响退出
                    logger.warning("[close] 工具源关闭失败: %s", exc)
        closer = getattr(self.store, "close", None)
        if closer is not None:
            try:
                await closer()
            except Exception:
                pass

    # ---------- 主入口 ----------
    def pack(self, name: str) -> Any | None:
        """按名字取已装配的领域包（服务层做支付确认等业务编排时用）。"""
        return next((p for p in self._resolved.packs if getattr(p, "name", "") == name), None)

    async def _prune_traces(self, session_id: str, history: list[Message]) -> None:
        """只保留最近 N 轮的工具痕迹，避免 tool 消息无限堆积。

        上下文窗口本就只回放 2 轮，库里留太多没有意义；工具调用少时直接跳过。
        """
        pruner = getattr(self.store, "prune_tool_traces", None)
        if pruner is None:
            return
        keep = max(1, int(self.trace_keep_turns))
        turns_in_history = sum(1 for m in history if m.role == "user")
        if turns_in_history <= keep + 1:  # 留一点余量，避免每轮都跑删除
            return
        try:
            removed = await pruner(session_id, keep_turns=keep)
        except Exception as exc:  # 清理失败不影响对话
            logger.warning("[trace] 清理失败 sid=%s err=%s", session_id, exc)
            return
        if removed:
            logger.info("[trace] 清理旧工具痕迹 sid=%s 删除=%d 条", session_id, removed)

    async def _persist_trace(self, ctx: ExecutionContext, messages: list[Message]) -> None:
        """工具轮次结束即落库，崩溃/断连时已完成的工具结果不丢，重发可直接复用。"""
        if not ctx.scratch.get("persist"):
            return
        for m in messages:
            m.run_id = ctx.run_id  # 历史回放时按 run 取过程事件
        await self.store.append(
            ctx.session_id, messages, tenant=ctx.tenant, owner=ctx.owner,
        )

    async def _load_state(self, session_id: str) -> dict[str, Any]:
        """读会话级快照（地址簿/购物车等跨轮状态）；不支持时返回空。

        CachedStore 现在直接代理 load_state，不必再手工剥 primary。
        """
        loader = getattr(self.store, "load_state", None)
        if loader is None:
            return {}
        try:
            return await loader(session_id) or {}
        except Exception as exc:  # 快照读失败不能拖垮对话
            logger.warning("[state] 读取失败 sid=%s err=%s", session_id, exc)
            return {}

    async def _save_state(self, session_id: str, snapshot: dict[str, Any], tenant: str | None) -> None:
        saver = getattr(self.store, "save_state", None)
        if saver is None:
            return
        try:
            await saver(session_id, snapshot, tenant=tenant)
        except Exception as exc:
            logger.warning("[state] 落库失败 sid=%s err=%s", session_id, exc)

    async def _load_preferences(self, owner: str | None) -> dict[str, Any]:
        """读用户长期偏好（预算/尺码/口味）注入 prompt；失败不影响对话。"""
        if not owner:
            return {}
        loader = getattr(self.store, "load_preferences", None)
        if loader is None:
            return {}
        try:
            prefs = await loader(owner)
        except Exception as exc:  # 偏好挂掉不能拖垮整轮
            logger.warning("[prefs] 读取失败 owner=%s err=%s", owner, exc)
            return {}
        if prefs:
            logger.info("[prefs] owner=%s keys=%s", owner, ",".join(sorted(prefs)))
        return prefs or {}

    async def _route(
        self, ctx: ExecutionContext, state: RunState, message: str, requested_plan: str | None
    ) -> Any:
        """按需路由本轮范式。

        仅在「调用方没有显式指定 plan」且「默认 plan=auto」时启用：
        显式 plan（请求参数 / 宿主配置）永远优先，规则路由只做 auto 的决策。
        """
        if requested_plan is not None or self.plan != "auto" or self.router is None:
            return None
        try:
            return await self.router.decide(ctx, state, message)
        except Exception as exc:  # 路由失败不能拖垮对话，回退 auto
            logger.warning("[route] 路由失败，回退 auto: %s", exc)
            return None

    def _pick_paradigm(
        self, requested_plan: str | None, decision: Any, has_tools: bool
    ) -> str:
        """把路由器/显式参数的选择收敛成已注册的范式名。"""
        candidate = (
            decision.paradigm if decision is not None
            else (requested_plan or self.plan)
        )
        try:
            return self.executor.pick(candidate, has_tools).name
        except ValueError:
            logger.warning("[route] 未知范式 %r，回退 %s", candidate, self.plan)
            return self.executor.pick(self.plan, has_tools).name

    async def stream(
        self,
        session_id: str,
        message: str,
        *,
        user_ref: str | None = None,
        tenant: str | None = None,
        owner: str | None = None,
        headers: dict[str, str] | None = None,
        plan: str | None = None,
        persist: bool = True,
        context: dict[str, Any] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        await self.setup()
        ctx = ExecutionContext(
            session_id=session_id,
            user_ref=user_ref,
            tenant=tenant,
            owner=owner,
            run_id=new_session_id(),
            trace=self.ports.trace,
            approval=getattr(self.ports, "approval", None),
            headers=dict(headers or {}),
        )
        ctx.scratch["user_text"] = message
        ctx.scratch["turn_bus"] = self.turn_bus
        ctx.scratch["context"] = dict(context or {})
        clearer = getattr(self.turn_bus, "clear_cancel", None)
        if clearer is not None:
            try:
                await clearer(session_id)  # 上一轮被停止后，别把新回合立刻判成取消
            except Exception:
                pass

        history: list[Message] = await self.store.load(session_id, owner=owner)
        ctx.scratch["persist"] = persist
        if persist:
            await self._open_turn(session_id, message, history, tenant, owner)
        await self._start_run(ctx.run_id, session_id)

        prev_state = await self._load_state(session_id)
        preferences = await self._load_preferences(owner)
        built = self.builder.build(ctx, history, message, preferences=preferences)
        self.pipeline.toolset = built.toolset  # 技能可能收窄了工具

        active_skill = self.skills.get(built.active_skill) if built.active_skill else None
        state = RunState(
            messages=built.messages,
            user_text=message,
            extra={
                "skill": built.active_skill,
                # 规划器只需要技能目标和工具边界，不需要技能正文里的输出格式
                "skill_brief": (
                    active_skill.plan_prompt(built.toolset.names) if active_skill else ""
                ),
                "prev_state": prev_state,
                "context": dict(context or {}),
            },
        )
        has_tools = len(built.toolset) > 0
        decision = await self._route(ctx, state, message, plan)
        paradigm = self._pick_paradigm(plan, decision, has_tools)
        if decision is not None:
            logger.info(
                "[route] intent=%s paradigm=%s risk=%s confidence=%.2f reason=%s",
                getattr(decision, "intent", ""), paradigm,
                getattr(decision, "risk_level", ""),
                float(getattr(decision, "confidence", 0.0) or 0.0),
                getattr(decision, "reason", ""),
            )
        logger.info(
            "[turn] run=%s session=%s tenant=%s skill=%s tools=%d plan=%s msg=%s",
            ctx.run_id, session_id, tenant, built.active_skill or "-",
            len(built.toolset), paradigm, message[:60],
        )
        for pack in self._resolved.packs:
            await pack.before_run(ctx, state)

        # 首帧先告诉前端「哪个会话、哪个 run」，临时会话才能立刻绑定并支持停止
        started = SessionStarted(
            session_id=session_id,
            run_id=ctx.run_id,
            skill=built.active_skill or "",
            paradigm=paradigm,
            message=message,
        )

        text_parts: list[str] = []
        wire_events: list[dict[str, Any]] = [to_wire(started)]
        done_event: Done | None = None

        yield started

        # 路由结果作为独立事件下发：前端可展示「为什么走 plan」，也便于回放排查
        if decision is not None:
            route_event = Route(
                intent=str(getattr(decision, "intent", "") or ""),
                skill=str(getattr(decision, "skill", "") or ""),
                paradigm=paradigm,
                max_turns=int(getattr(decision, "max_turns", 0) or 0),
                risk_level=str(getattr(decision, "risk_level", "") or ""),
                confidence=float(getattr(decision, "confidence", 0.0) or 0.0),
                reason=str(getattr(decision, "reason", "") or ""),
            )
            wire_events.append(to_wire(route_event))
            yield route_event

        try:
            async for event in self.executor.run(
                ctx, state, requested=paradigm, has_tools=len(built.toolset) > 0
            ):
                if isinstance(event, Done):
                    done_event = event  # 保证 done 是最后一帧：先把 after_run 的卡片发完
                    break
                if isinstance(event, TextDelta):
                    text_parts.append(event.text)
                if isinstance(event, BlockEvent):
                    if self.protocol == "text":
                        continue
                    state.blocks.append(event.block.to_wire())
                wire_events.append(to_wire(event))
                yield event
        finally:
            # 技能收窄只对本轮有效：回合结束必须还原，否则并行的 REST 接口会 503 tool_missing
            self.pipeline.toolset = self.base_toolset

        for pack in self._resolved.packs:
            for block in await pack.after_run(ctx, state):
                if self.protocol == "text":
                    continue
                event = BlockEvent(block=block)
                state.blocks.append(block.to_wire())
                wire_events.append(to_wire(event))
                yield event

        snapshot = await self._snapshot(ctx, state, session_id, history, built.active_skill, paradigm)
        if self.protocol != "text":
            state_ev = StateEvent(snapshot=snapshot)
            wire_events.append(to_wire(state_ev))
            yield state_ev

        if done_event is None:
            done_event = Done(reason="stop")
        if not done_event.usage and state.extra.get("usage"):
            # 各 Runner 都可把 token 用量写进 extra，这里统一挂到 done 帧
            done_event = Done(reason=done_event.reason, usage=state.extra["usage"])
        logger.info(
            "[done] run=%s reason=%s text=%d字 blocks=%d usage=%s",
            ctx.run_id, done_event.reason, len("".join(text_parts)), len(state.blocks),
            done_event.usage or {},
        )
        wire_events.append(to_wire(done_event))
        # 先落库再发 done：客户端收到 done 立刻断开时，回答已经写进库
        if persist:
            await self.store.append(
                session_id,
                [Message(role="assistant", content="".join(text_parts), blocks=state.blocks, run_id=ctx.run_id)],
                tenant=ctx.tenant,
                owner=owner,
            )
            await self._prune_traces(session_id, history)
        await self._save_state(session_id, snapshot, tenant)
        await self.ports.run_store.save(ctx.run_id, session_id, wire_events)
        await self._finish_run(ctx.run_id, done_event.reason)
        yield done_event

    async def _snapshot(
        self,
        ctx: ExecutionContext,
        state: RunState,
        session_id: str,
        history: list[Message],
        skill: str | None,
        paradigm: str,
    ) -> dict[str, Any]:
        """合并各领域包的状态片段，并补齐会话级字段（前端 StateSnapshot 的形状）。"""
        snapshot: dict[str, Any] = dict(state.extra.get("prev_state") or {})
        for pack in self._resolved.packs:
            try:
                delta = await pack.snapshot(ctx, state)
            except Exception as exc:  # 单个包出错不影响整轮落库
                logger.warning("[state] %s.snapshot 失败 err=%s", getattr(pack, "name", "pack"), exc)
                continue
            if delta:
                snapshot.update(delta)
        snapshot.update(
            {
                "session_id": session_id,
                "active_run_id": ctx.run_id,
                "active_skill": skill or "",
                "paradigm": paradigm,
                "message_count": len(history) + 2,
            }
        )
        return snapshot

    async def _open_turn(
        self,
        session_id: str,
        message: str,
        history: list[Message],
        tenant: str | None,
        owner: str | None,
    ) -> None:
        """开流即落库：补上一轮的中断标记，再写本轮 user 消息。"""
        batch: list[Message] = []
        if history and history[-1].role == "user":
            # 上一轮崩在用户消息之后、回答之前：补一条中断标记，保证 user/assistant 交替
            batch.append(Message(role="assistant", content=_INTERRUPTED))
        batch.append(Message(role="user", content=message))
        await self.store.append(session_id, batch, tenant=tenant, owner=owner)

    async def _start_run(self, run_id: str, session_id: str) -> None:
        starter = getattr(self.ports.run_store, "start", None)
        if starter is None:
            return
        try:
            await starter(run_id, session_id)
        except Exception as exc:  # 占位失败不影响对话
            logger.warning("[turn] run 占位失败 run=%s err=%s", run_id, exc)

    async def _finish_run(self, run_id: str, reason: str) -> None:
        finisher = getattr(self.ports.run_store, "finish", None)
        if finisher is None:
            return
        try:
            await finisher(run_id, _RUN_STATUS.get(reason, reason))
        except Exception as exc:  # 收尾失败不影响已经发出的回答
            logger.warning("[done] run 状态更新失败 run=%s err=%s", run_id, exc)

    async def invoke(self, session_id: str, message: str, **kwargs: Any) -> Result:
        text_parts: list[str] = []
        blocks: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        async for event in self.stream(session_id, message, **kwargs):
            events.append(to_wire(event))
            if isinstance(event, TextDelta):
                text_parts.append(event.text)
            elif isinstance(event, BlockEvent):
                blocks.append(event.block.to_wire())
        return Result(text="".join(text_parts), blocks=blocks, events=events, session_id=session_id)

    async def run_once(self, message: str, **kwargs: Any) -> Result:
        """无状态单轮，适合脚本与测试。"""
        return await self.invoke(f"once-{new_session_id()}", message, persist=False, **kwargs)


def is_done(event: AgentEvent) -> bool:
    return isinstance(event, Done)
