"""TurnBus：同一会话同一时刻只允许一个回合执行，并支持 SSE 断线重放。

两个实现：
- RedisTurnBus：多实例部署（SET NX EX 抢租约 + Stream 事件流）
- LocalTurnBus：单实例 / 测试，纯内存

语义：
- acquire 失败表示"该会话正在被别的实例处理"，调用方应返回 409 或等待
- publish/read 用 stream id 做游标，前端带 last_id 重连即可续流
- cancel 是标记位，执行方在每个工具边界检查
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any


class LocalTurnBus:
    """单实例实现：内存锁 + 事件列表。"""

    def __init__(self) -> None:
        self._leases: dict[str, tuple[str, float]] = {}
        self._events: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self._cancelled: set[str] = set()
        self._lock = asyncio.Lock()
        self._seq = 0

    async def acquire(self, session_id: str, ttl: int = 120) -> str | None:
        async with self._lock:
            now = time.time()
            current = self._leases.get(session_id)
            if current and current[1] > now:
                return None
            token = uuid.uuid4().hex[:12]
            self._leases[session_id] = (token, now + ttl)
            return token

    async def renew(self, session_id: str, token: str, ttl: int = 120) -> bool:
        async with self._lock:
            current = self._leases.get(session_id)
            if not current or current[0] != token:
                return False
            self._leases[session_id] = (token, time.time() + ttl)
            return True

    async def release(self, session_id: str, token: str) -> None:
        async with self._lock:
            current = self._leases.get(session_id)
            if current and current[0] == token:
                self._leases.pop(session_id, None)

    async def publish(self, session_id: str, event: dict[str, Any]) -> str:
        self._seq += 1
        event_id = f"{int(time.time() * 1000)}-{self._seq}"
        self._events.setdefault(session_id, []).append((event_id, event))
        # 只保留最近 500 条，避免内存无限增长
        if len(self._events[session_id]) > 500:
            self._events[session_id] = self._events[session_id][-500:]
        return event_id

    async def read(self, session_id: str, last_id: str = "0", limit: int = 200) -> list[tuple[str, dict[str, Any]]]:
        rows = self._events.get(session_id, [])
        if last_id in ("0", "", None):
            return rows[-limit:]
        ids = [eid for eid, _ in rows]
        if last_id not in ids:
            return rows[-limit:]
        start = ids.index(last_id) + 1
        return rows[start:start + limit]

    async def cancel(self, session_id: str) -> None:
        self._cancelled.add(session_id)

    async def is_cancelled(self, session_id: str) -> bool:
        return session_id in self._cancelled

    async def clear_cancel(self, session_id: str) -> None:
        self._cancelled.discard(session_id)


class RedisTurnBus:
    def __init__(self, redis_url: str, prefix: str = "shop_agent:turn") -> None:
        try:
            import redis.asyncio as aioredis
        except ImportError as exc:  # pragma: no cover
            raise ImportError("需要安装: pip install 'wantobuy-shop-agent[redis]'") from exc
        self._redis = aioredis.from_url(redis_url, decode_responses=True)
        self.prefix = prefix

    def _lease_key(self, sid: str) -> str:
        return f"{self.prefix}:lease:{sid}"

    def _stream_key(self, sid: str) -> str:
        return f"{self.prefix}:events:{sid}"

    def _cancel_key(self, sid: str) -> str:
        return f"{self.prefix}:cancel:{sid}"

    async def acquire(self, session_id: str, ttl: int = 120) -> str | None:
        token = uuid.uuid4().hex[:12]
        ok = await self._redis.set(self._lease_key(session_id), token, nx=True, ex=ttl)
        return token if ok else None

    async def renew(self, session_id: str, token: str, ttl: int = 120) -> bool:
        # 只有持有者才能续期
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('expire', KEYS[1], ARGV[2]) else return 0 end"
        )
        return bool(await self._redis.eval(script, 1, self._lease_key(session_id), token, ttl))

    async def release(self, session_id: str, token: str) -> None:
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end"
        )
        await self._redis.eval(script, 1, self._lease_key(session_id), token)

    async def publish(self, session_id: str, event: dict[str, Any]) -> str:
        key = self._stream_key(session_id)
        event_id = await self._redis.xadd(
            key,
            {"data": json.dumps(event, ensure_ascii=False)},
            maxlen=2000,
            approximate=True,
        )
        await self._redis.expire(key, 3600)
        return event_id

    async def read(self, session_id: str, last_id: str = "0", limit: int = 200) -> list[tuple[str, dict[str, Any]]]:
        key = self._stream_key(session_id)
        rows = await self._redis.xrange(key, min=f"({last_id}" if last_id not in ("0", "") else "-", max="+", count=limit)
        return [(event_id, json.loads(data["data"])) for event_id, data in rows]

    async def cancel(self, session_id: str) -> None:
        await self._redis.set(self._cancel_key(session_id), "1", ex=300)

    async def is_cancelled(self, session_id: str) -> bool:
        return bool(await self._redis.exists(self._cancel_key(session_id)))

    async def clear_cancel(self, session_id: str) -> None:
        await self._redis.delete(self._cancel_key(session_id))

    async def close(self) -> None:
        await self._redis.aclose()


def make_turn_bus(spec: str | None = None):
    """spec: None/"" -> LocalTurnBus；redis://... -> RedisTurnBus。"""
    if not spec:
        return LocalTurnBus()
    if spec.startswith("redis://"):
        return RedisTurnBus(spec)
    raise ValueError(f"unsupported turn bus spec: {spec!r}")
