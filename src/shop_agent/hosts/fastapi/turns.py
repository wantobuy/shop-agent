"""回合运行时：租约 + 事件缓冲 + 跟随 + 停止。

HTTP 宿主（kit）与自定义宿主（比如只想要自己的路由形状）共用同一份机制，
宿主只需决定「路径与响应形状」，不要再各写一遍 pump / lease / buffer。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from ...core.protocol import to_wire
from ...core.store.base import SessionOwnershipError

logger = logging.getLogger("shop_agent.turn")


class TurnBusy(RuntimeError):
    """该会话已有回合在跑（租约被占），宿主应返回 409。"""

    def __init__(self, session_id: str) -> None:
        super().__init__(f"session {session_id} 正在处理中")
        self.session_id = session_id


@dataclass
class Turn:
    session_id: str
    token: str | None = None
    buffer: list[dict[str, Any]] = field(default_factory=list)
    # buffer[0] 的绝对序号：溢出裁剪后，跟随者仍能继续向前
    base: int = 0
    task: asyncio.Task | None = None
    finished: bool = False
    overflowed: bool = False
    started_at: float = field(default_factory=time.time)


def sse(payload: Any) -> str:
    """一条 SSE 帧；字符串按原样（用于 `[DONE]` 与注释帧）。"""
    if isinstance(payload, str):
        return f"data: {payload}\n\n"
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class TurnManager:
    def __init__(
        self,
        turn_bus: Any = None,
        *,
        lease_ttl: int = 300,
        heartbeat: float = 15.0,
        buffer_limit: int = 4000,
    ) -> None:
        self._default_bus = turn_bus
        self.lease_ttl = int(lease_ttl)
        self.heartbeat = float(heartbeat)
        self.buffer_limit = int(buffer_limit)
        self._turns: dict[str, Turn] = {}

    def bus(self, agent: Any = None) -> Any:
        if self._default_bus is not None:
            return self._default_bus
        return getattr(agent, "turn_bus", None)

    def get(self, session_id: str) -> Turn | None:
        return self._turns.get(session_id)

    async def start(
        self, agent: Any, session_id: str, message: str, **kwargs: Any
    ) -> Turn:
        """抢租约并后台开流。抢不到抛 TurnBusy；SSE 断开不影响这个任务。"""
        bus = self.bus(agent)
        token: str | None = None
        if bus is not None:
            token = await bus.acquire(session_id, ttl=self.lease_ttl)
            if token is None:
                logger.info("[turn] 拒绝并发 sid=%s（已有回合在跑）", session_id)
                raise TurnBusy(session_id)
        logger.info("[turn] 开始 sid=%s lease=%s", session_id, "ok" if token else "local")
        turn = Turn(session_id=session_id, token=token)
        self._turns[session_id] = turn
        turn.task = asyncio.create_task(self._pump(agent, turn, message, kwargs, bus))
        return turn

    async def cancel(self, session_id: str, agent: Any = None) -> bool:
        """打取消标记（跨实例）并取消本地任务。"""
        bus = self.bus(agent)
        if bus is not None:
            with suppress(Exception):
                await bus.cancel(session_id)
        turn = self._turns.get(session_id)
        task = turn.task if turn is not None else None
        if task is not None:
            task.cancel()
        logger.info("[turn] 取消请求 sid=%s 本地任务=%s", session_id, task is not None)
        return task is not None

    async def replay(self, agent: Any, session_id: str, last_id: str = "0") -> list[dict[str, Any]]:
        """从 turn bus 取事件（跨实例 / 已结束的回合）。"""
        bus = self.bus(agent)
        if bus is None:
            return []
        with suppress(Exception):
            rows = await bus.read(session_id, last_id=last_id)
            return [event for _, event in rows]
        return []

    async def follow(
        self,
        turn: Turn,
        start: int = 0,
        prelude: list[dict[str, Any]] | None = None,
        done_frame: bool = True,
    ) -> AsyncIterator[str]:
        """跟随回合：先回放已产生事件，再增量推送 + 心跳。"""
        for wire in prelude or []:
            yield sse(wire)
        cursor = int(start)  # 绝对序号，而不是 list index
        if cursor < turn.base:
            logger.warning(
                "[turn] 跟随落后 sid=%s cursor=%d base=%d，跳到最早可用事件",
                turn.session_id, cursor, turn.base,
            )
            cursor = turn.base
        idle = 0.0
        tick = 0.2
        while True:
            buffer = turn.buffer
            while cursor - turn.base < len(buffer):
                yield sse(buffer[cursor - turn.base])
                cursor += 1
                idle = 0.0
            if turn.finished and cursor - turn.base >= len(buffer):
                break
            await asyncio.sleep(tick)
            idle += tick
            if idle >= self.heartbeat:
                idle = 0.0
                yield ": ping\n\n"  # 注释帧：防代理把空闲连接掐掉
        if done_frame:
            yield sse("[DONE]")

    # ---------- 内部 ----------
    async def _pump(
        self,
        agent: Any,
        turn: Turn,
        message: str,
        kwargs: dict[str, Any],
        bus: Any,
    ) -> None:
        run_id: str | None = None
        keeper = asyncio.create_task(self._keep_lease(bus, turn))
        try:
            async for event in agent.stream(turn.session_id, message, **kwargs):
                wire = to_wire(event)
                if run_id is None and wire.get("type") == "session.started":
                    run_id = str(wire.get("run_id") or "")
                self._emit(turn, wire)
                if bus is not None:
                    with suppress(Exception):
                        await bus.publish(turn.session_id, wire)
        except asyncio.CancelledError:
            if run_id:
                await self._finish(agent, run_id, "cancelled")
            self._emit(turn, {"type": "done", "reason": "cancelled", "usage": {}})
            raise
        except SessionOwnershipError as exc:
            self._emit(turn, {"type": "error", "code": "forbidden", "message": str(exc)})
            self._emit(turn, {"type": "done", "reason": "error", "usage": {}})
        except Exception as exc:  # 装配/下游异常也要有明确帧
            logger.exception("[turn] 回合异常 sid=%s", turn.session_id)
            self._emit(turn, {"type": "error", "code": type(exc).__name__, "message": str(exc)})
            self._emit(turn, {"type": "done", "reason": "error", "usage": {}})
        finally:
            keeper.cancel()
            turn.finished = True
            logger.info(
                "[turn] 结束 sid=%s run=%s 事件=%d 耗时=%.1fs",
                turn.session_id, run_id or "-", len(turn.buffer), time.time() - turn.started_at,
            )
            if self._turns.get(turn.session_id) is turn:
                self._turns.pop(turn.session_id, None)
            if bus is not None and turn.token:
                with suppress(Exception):
                    await bus.release(turn.session_id, turn.token)

    def _emit(self, turn: Turn, wire: dict[str, Any]) -> None:
        turn.buffer.append(wire)
        if len(turn.buffer) > self.buffer_limit:
            drop = len(turn.buffer) - self.buffer_limit
            del turn.buffer[:drop]
            turn.base += drop
            if not turn.overflowed:
                turn.overflowed = True
                logger.warning(
                    "[turn] 事件缓冲溢出 sid=%s limit=%d 已丢弃=%d",
                    turn.session_id, self.buffer_limit, drop,
                )

    async def _keep_lease(self, bus: Any, turn: Turn) -> None:
        """长回合自动续租：否则跑过 lease_ttl 就被别的实例认为空闲。"""
        if bus is None or not turn.token:
            return
        interval = max(15, self.lease_ttl // 3)
        try:
            while not turn.finished:
                await asyncio.sleep(interval)
                if turn.finished:
                    return
                with suppress(Exception):
                    await bus.renew(turn.session_id, turn.token, ttl=self.lease_ttl)
        except asyncio.CancelledError:
            return

    async def _finish(self, agent: Any, run_id: str, status: str) -> None:
        store = getattr(getattr(agent, "ports", None), "run_store", None)
        finisher = getattr(store, "finish", None)
        if finisher is None:
            return
        with suppress(Exception):
            await finisher(run_id, status)