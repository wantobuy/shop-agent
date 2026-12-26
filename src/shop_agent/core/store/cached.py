"""缓存包装：权威存储 + Redis 热缓存。

对应老服务 "_persist_session 先 Postgres 再 Redis" 的语义，但把方向反过来：
**权威永远是正确的，缓存只负责加速**，缓存任何异常都只记 warning 并穿透到权威。

读：命中缓存直接返回；未命中查权威并回灌。
写：先写权威，再删缓存（下次读自动重建，避免多实例读改写冲突）。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from .base import Message, SessionMeta

logger = logging.getLogger("shop_agent.store")


class CachedStore:
    def __init__(
        self,
        primary: Any,
        redis_url: str,
        ttl: int = 300,
        prefix: str = "shop_agent:cache",
    ) -> None:
        try:
            import redis.asyncio as aioredis
        except ImportError as exc:  # pragma: no cover
            raise ImportError("需要安装: pip install 'wantobuy-shop-agent[redis]'") from exc
        self.primary = primary
        self._redis = aioredis.from_url(redis_url, decode_responses=True)
        self.ttl = ttl
        self.prefix = prefix

    def _key(self, session_id: str, owner: str | None = None) -> str:
        # owner 进 key：缓存命中也不能绕过归属隔离
        return f"{self.prefix}:msg:{session_id}:{owner or '-'}"

    async def load(self, session_id: str, owner: str | None = None) -> list[Message]:
        key = self._key(session_id, owner)
        try:
            raw = await self._redis.get(key)
            if raw:
                return [Message.from_dict(item) for item in json.loads(raw)]
        except Exception as exc:  # 缓存故障不影响正确性
            logger.warning("[store] 读缓存失败 sid=%s: %s", session_id, exc)

        messages = await self.primary.load(session_id, owner=owner)
        try:
            await self._redis.set(
                key,
                json.dumps([m.to_dict() for m in messages], ensure_ascii=False),
                ex=self.ttl,
            )
        except Exception as exc:
            logger.warning("[store] 回灌缓存失败 sid=%s: %s", session_id, exc)
        return messages

    async def append(
        self,
        session_id: str,
        messages: list[Message],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        # 先落权威；归属校验也在权威层完成，缓存不参与鉴权
        await self.primary.append(session_id, messages, tenant=tenant, owner=owner)
        await self._drop(session_id, owner)

    async def list_sessions(
        self,
        tenant: str | None = None,
        owner: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[SessionMeta]:
        return await self.primary.list_sessions(tenant, owner=owner, limit=limit, offset=offset)

    async def delete(self, session_id: str, owner: str | None = None) -> None:
        await self.primary.delete(session_id, owner=owner)
        await self._drop(session_id)

    async def rename(self, session_id: str, title: str, owner: str | None = None) -> bool:
        done = await self.primary.rename(session_id, title, owner=owner)
        if done:
            await self._drop(session_id)
        return done

    # ---------- 执行态快照：代理到权威存储（状态不进缓存，避免双写不一致）----------
    async def load_state(self, session_id: str) -> dict[str, Any]:
        loader = getattr(self.primary, "load_state", None)
        return await loader(session_id) if loader is not None else {}

    async def save_state(
        self,
        session_id: str,
        state: dict[str, Any],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        saver = getattr(self.primary, "save_state", None)
        if saver is not None:
            await saver(session_id, state, tenant=tenant, owner=owner)

    # 偏好 / 运行记录只走权威存储：更新频率低，缓存收益不值当
    async def load_preferences(self, owner: str) -> dict[str, Any]:
        loader = getattr(self.primary, "load_preferences", None)
        return await loader(owner) if loader else {}

    async def save_preference(self, *args: Any, **kwargs: Any) -> None:
        saver = getattr(self.primary, "save_preference", None)
        if saver is not None:
            await saver(*args, **kwargs)

    async def delete_preference(self, *args: Any, **kwargs: Any) -> None:
        deleter = getattr(self.primary, "delete_preference", None)
        if deleter is not None:
            await deleter(*args, **kwargs)

    async def list_runs(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        lister = getattr(self.primary, "list_runs", None)
        return await lister(session_id, limit=limit) if lister else []

    async def prune_tool_traces(self, session_id: str, keep_turns: int = 4) -> int:
        pruner = getattr(self.primary, "prune_tool_traces", None)
        if pruner is None:
            return 0
        removed = await pruner(session_id, keep_turns=keep_turns)
        if removed:
            await self._drop(session_id)  # 历史变了，缓存必须失效
        return removed

    async def load_events(self, run_id: str) -> list[dict[str, Any]]:
        loader = getattr(self.primary, "load_events", None)
        return await loader(run_id) if loader else []

    async def save_approval(self, *args: Any, **kwargs: Any) -> None:
        saver = getattr(self.primary, "save_approval", None)
        if saver is not None:
            await saver(*args, **kwargs)

    async def get_approval_by_nonce(self, nonce: str, owner: str | None = None) -> dict[str, Any] | None:
        loader = getattr(self.primary, "get_approval_by_nonce", None)
        return await loader(nonce, owner=owner) if loader else None

    async def decide_approval(
        self, approval_id: str, status: str, decided_by: str | None = None
    ) -> bool:
        decider = getattr(self.primary, "decide_approval", None)
        return await decider(approval_id, status, decided_by=decided_by) if decider else False

    async def _drop(self, session_id: str, owner: str | None = None) -> None:
        """失效缓存：给了 owner 只删该副本，否则删这个会话的所有副本。"""
        try:
            if owner is not None:
                await self._redis.delete(self._key(session_id, owner))
                return
            pattern = f"{self.prefix}:msg:{session_id}:*"
            async for key in self._redis.scan_iter(match=pattern):
                await self._redis.delete(key)
        except Exception as exc:
            logger.warning("[store] 失效缓存失败 sid=%s: %s", session_id, exc)

    async def close(self) -> None:
        try:
            await self._redis.aclose()
        except Exception:
            pass
