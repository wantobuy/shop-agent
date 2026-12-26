"""Redis 会话存储：多实例部署时共享历史。

key 规划：
    {prefix}:msg:{sid}    list，每条形如 Message JSON
    {prefix}:meta:{sid}   hash，title / tenant / updated_at
    {prefix}:index        zset，score = updated_at，member = sid
"""
from __future__ import annotations

import json
import time

from .base import Message, SessionMeta, assert_owner


class RedisStore:
    def __init__(self, url: str, prefix: str = "shop_agent", owner_check: bool = True) -> None:
        try:
            import redis.asyncio as aioredis
        except ImportError as exc:  # pragma: no cover
            raise ImportError("需要安装: pip install 'wantobuy-shop-agent[redis]'") from exc
        self._redis = aioredis.from_url(url, decode_responses=True)
        self.prefix = prefix
        self.owner_check = owner_check

    def _msg_key(self, sid: str) -> str:
        return f"{self.prefix}:msg:{sid}"

    def _meta_key(self, sid: str) -> str:
        return f"{self.prefix}:meta:{sid}"

    def _state_key(self, sid: str) -> str:
        return f"{self.prefix}:state:{sid}"

    @property
    def _index_key(self) -> str:
        return f"{self.prefix}:index"

    async def load(self, session_id: str, owner: str | None = None) -> list[Message]:
        if owner:
            assert_owner(session_id, await self._stored_owner(session_id), owner, self.owner_check)
        rows = await self._redis.lrange(self._msg_key(session_id), 0, -1)
        messages: list[Message] = []
        for row in rows:
            try:
                messages.append(Message.from_dict(json.loads(row)))
            except json.JSONDecodeError:
                continue
        return messages

    async def _stored_owner(self, session_id: str) -> str | None:
        return await self._redis.hget(self._meta_key(session_id), "owner")

    async def append(
        self,
        session_id: str,
        messages: list[Message],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        if not messages:
            return
        assert_owner(session_id, await self._stored_owner(session_id), owner, self.owner_check)
        key = self._msg_key(session_id)
        await self._redis.rpush(key, *[json.dumps(m.to_dict(), ensure_ascii=False) for m in messages])

        now = time.time()
        title = next((m.content[:30] for m in messages if m.role == "user" and m.content), "")
        mapping: dict[str, str] = {"updated_at": str(now)}
        if title:
            mapping["title"] = title
        if tenant:
            mapping["tenant"] = tenant
        if owner:
            mapping["owner"] = owner
        await self._redis.hset(self._meta_key(session_id), mapping=mapping)
        await self._redis.zadd(self._index_key, {session_id: now})

    async def list_sessions(
        self,
        tenant: str | None = None,
        owner: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[SessionMeta]:
        # 先按时间倒序多取一批，再在应用层过滤/分页（zset 不支持二级条件）
        ids = await self._redis.zrevrange(self._index_key, 0, 499)
        metas: list[SessionMeta] = []
        for sid in ids:
            meta = await self._redis.hgetall(self._meta_key(sid))
            if tenant is not None and meta.get("tenant") != tenant:
                continue
            if owner is not None and meta.get("owner") != owner:
                continue
            metas.append(
                SessionMeta(
                    session_id=sid,
                    title=meta.get("title", ""),
                    tenant=meta.get("tenant"),
                    owner=meta.get("owner"),
                    updated_at=float(meta.get("updated_at") or 0),
                    session_type=meta.get("session_type", ""),
                )
            )
        return metas[max(0, offset): max(0, offset) + max(0, limit)]

    async def delete(self, session_id: str, owner: str | None = None) -> None:
        assert_owner(
            session_id,
            await self._stored_owner(session_id),
            owner,
            self.owner_check,
        )
        await self._redis.delete(
            self._msg_key(session_id), self._meta_key(session_id), self._state_key(session_id)
        )
        await self._redis.zrem(self._index_key, session_id)

    async def rename(self, session_id: str, title: str, owner: str | None = None) -> bool:
        if not await self._redis.exists(self._meta_key(session_id)):
            return False
        assert_owner(
            session_id,
            await self._stored_owner(session_id),
            owner,
            self.owner_check,
        )
        await self._redis.hset(self._meta_key(session_id), "title", title)
        return True

    # ---------- 执行态快照 ----------
    async def load_state(self, session_id: str) -> dict:
        raw = await self._redis.get(self._state_key(session_id))
        if not raw:
            return {}
        try:
            return json.loads(raw) or {}
        except json.JSONDecodeError:
            return {}

    async def save_state(
        self,
        session_id: str,
        state: dict,
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        await self._redis.set(self._state_key(session_id), json.dumps(state or {}, ensure_ascii=False))
        mapping: dict[str, str] = {"updated_at": str(time.time())}
        if tenant:
            mapping["tenant"] = tenant
        if owner:
            mapping["owner"] = owner
        if state.get("session_type"):
            mapping["session_type"] = str(state["session_type"])
        await self._redis.hset(self._meta_key(session_id), mapping=mapping)
        await self._redis.zadd(self._index_key, {session_id: time.time()})

    async def prune_tool_traces(self, session_id: str, keep_turns: int = 4) -> int:
        """与 SqlStore 相同语义：只保留最近 keep_turns 轮的工具痕迹。

        list 无法按下标删除元素，只能读出后整体重写；无痕迹可删时不触碰 key。
        """
        key = self._msg_key(session_id)
        rows = await self._redis.lrange(key, 0, -1)
        if not rows:
            return 0
        parsed: list[dict] = []
        for row in rows:
            try:
                parsed.append(json.loads(row))
            except json.JSONDecodeError:
                parsed.append({})
        users = [i for i, msg in enumerate(parsed) if msg.get("role") == "user"]
        if len(users) <= keep_turns:
            return 0
        cut = users[-keep_turns]
        kept: list[str] = []
        removed = 0
        for idx, (raw, msg) in enumerate(zip(rows, parsed)):
            is_trace = msg.get("role") == "tool" or (
                msg.get("role") == "assistant" and msg.get("tool_calls")
            )
            if is_trace and idx < cut:
                removed += 1
                continue
            kept.append(raw)
        if removed:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.delete(key)
                if kept:
                    pipe.rpush(key, *kept)
                await pipe.execute()  # 事务内重写，避免中途被读到半截历史
        return removed

    async def close(self) -> None:
        await self._redis.aclose()
