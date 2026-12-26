"""Postgres 会话存储：自建两张表，首次使用时自动建表。

表名带前缀，避免与业务库既有表冲突：
    shop_agent_sessions   session_id / title / tenant / updated_at
    shop_agent_messages   session_id / seq / payload
"""
from __future__ import annotations

import asyncio
import json
import time

from .base import Message, SessionMeta

_DDL = """
CREATE TABLE IF NOT EXISTS shop_agent_sessions (
    session_id  TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    tenant      TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS shop_agent_messages (
    session_id  TEXT NOT NULL REFERENCES shop_agent_sessions(session_id) ON DELETE CASCADE,
    seq         BIGSERIAL,
    payload     JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_shop_agent_sessions_updated
    ON shop_agent_sessions (updated_at DESC);
"""


class PostgresStore:
    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 5) -> None:
        try:
            import asyncpg  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise ImportError("需要安装: pip install 'wantobuy-shop-agent[postgres]'") from exc
        self.dsn = dsn
        self.min_size = min_size
        self.max_size = max_size
        self._pool = None
        self._lock = asyncio.Lock()

    async def _ensure(self):
        if self._pool is not None:
            return self._pool
        async with self._lock:
            if self._pool is None:
                import asyncpg

                self._pool = await asyncpg.create_pool(
                    self.dsn, min_size=self.min_size, max_size=self.max_size
                )
                async with self._pool.acquire() as conn:
                    await conn.execute(_DDL)
        return self._pool

    async def load(self, session_id: str) -> list[Message]:
        pool = await self._ensure()
        rows = await pool.fetch(
            "SELECT payload FROM shop_agent_messages WHERE session_id = $1 ORDER BY seq",
            session_id,
        )
        messages: list[Message] = []
        for row in rows:
            payload = row["payload"]
            data = json.loads(payload) if isinstance(payload, str) else payload
            messages.append(Message.from_dict(data))
        return messages

    async def append(self, session_id: str, messages: list[Message]) -> None:
        if not messages:
            return
        pool = await self._ensure()
        title = next((m.content[:30] for m in messages if m.role == "user" and m.content), "")
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO shop_agent_sessions (session_id, title, updated_at)
                    VALUES ($1, $2, now())
                    ON CONFLICT (session_id) DO UPDATE
                       SET updated_at = now(),
                           title = CASE WHEN shop_agent_sessions.title = ''
                                        THEN EXCLUDED.title
                                        ELSE shop_agent_sessions.title END
                    """,
                    session_id,
                    title,
                )
                await conn.executemany(
                    "INSERT INTO shop_agent_messages (session_id, payload) VALUES ($1, $2::jsonb)",
                    [(session_id, json.dumps(m.to_dict(), ensure_ascii=False)) for m in messages],
                )

    async def list_sessions(self, tenant: str | None = None) -> list[SessionMeta]:
        pool = await self._ensure()
        if tenant is None:
            rows = await pool.fetch(
                "SELECT session_id, title, tenant, updated_at FROM shop_agent_sessions "
                "ORDER BY updated_at DESC LIMIT 200"
            )
        else:
            rows = await pool.fetch(
                "SELECT session_id, title, tenant, updated_at FROM shop_agent_sessions "
                "WHERE tenant = $1 ORDER BY updated_at DESC LIMIT 200",
                tenant,
            )
        return [
            SessionMeta(
                session_id=row["session_id"],
                title=row["title"] or "",
                tenant=row["tenant"],
                updated_at=row["updated_at"].timestamp() if row["updated_at"] else time.time(),
            )
            for row in rows
        ]

    async def delete(self, session_id: str) -> None:
        pool = await self._ensure()
        await pool.execute("DELETE FROM shop_agent_sessions WHERE session_id = $1", session_id)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
