"""Postgres 运行时存储：一套连接池同时承担会话、消息、过程事件、任务、审批、工具账本。

表结构（前缀 shop_agent_，与业务库既有表隔离）：
    shop_agent_sessions      会话元数据 + state_json 执行态快照
    shop_agent_messages      消息历史（只追加）
    shop_agent_runs          一轮执行的记录（status / plan / budget）
    shop_agent_run_events    过程事件（trace，可重进恢复）
    shop_agent_task_steps    plan 步骤与断点（step_key 幂等）
    shop_agent_approvals     审批意图（支付/退款/大额，含 nonce/过期/审批人）
    shop_agent_tool_calls    工具调用账本（含 latency / 幂等键 / 状态）
    shop_agent_preferences   用户长期偏好（预算/尺码/口味）
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from .base import Message, SessionMeta, assert_owner

_DDL = """
CREATE TABLE IF NOT EXISTS shop_agent_sessions (
    session_id  TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    tenant      TEXT,
    owner       TEXT,
    state_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE shop_agent_sessions ADD COLUMN IF NOT EXISTS owner TEXT;
CREATE TABLE IF NOT EXISTS shop_agent_messages (
    session_id  TEXT NOT NULL REFERENCES shop_agent_sessions(session_id) ON DELETE CASCADE,
    seq         BIGSERIAL,
    payload     JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, seq)
);
CREATE TABLE IF NOT EXISTS shop_agent_runs (
    run_id      TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'running',
    plan        JSONB,
    budget      JSONB,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS shop_agent_run_events (
    run_id      TEXT NOT NULL,
    seq         BIGSERIAL,
    session_id  TEXT NOT NULL,
    event       JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS shop_agent_task_steps (
    run_id      TEXT NOT NULL,
    step_key    TEXT NOT NULL,
    idx         INT NOT NULL DEFAULT 0,
    title       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'pending',
    output      JSONB,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, step_key)
);
CREATE TABLE IF NOT EXISTS shop_agent_approvals (
    approval_id TEXT PRIMARY KEY,
    run_id      TEXT,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
    status      TEXT NOT NULL DEFAULT 'pending',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at  TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS shop_agent_tool_calls (
    id          BIGSERIAL PRIMARY KEY,
    run_id      TEXT NOT NULL,
    session_id  TEXT NOT NULL,
    name        TEXT NOT NULL,
    arguments   JSONB,
    ok          BOOLEAN NOT NULL,
    latency_ms  INT NOT NULL DEFAULT 0,
    error       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- 幂等与两段式状态：下单/支付重放时靠 (session_id, idempotency_key) 唯一键拦住
ALTER TABLE shop_agent_tool_calls ADD COLUMN IF NOT EXISTS idempotency_key TEXT;
ALTER TABLE shop_agent_tool_calls ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'succeeded';
ALTER TABLE shop_agent_tool_calls ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ;
CREATE UNIQUE INDEX IF NOT EXISTS ux_shop_agent_tool_calls_idem
    ON shop_agent_tool_calls (session_id, idempotency_key) WHERE idempotency_key IS NOT NULL;

-- 审批：一次性令牌 + 归属 + 过期 + 审批人
ALTER TABLE shop_agent_approvals ADD COLUMN IF NOT EXISTS nonce TEXT;
ALTER TABLE shop_agent_approvals ADD COLUMN IF NOT EXISTS owner TEXT;
ALTER TABLE shop_agent_approvals ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
ALTER TABLE shop_agent_approvals ADD COLUMN IF NOT EXISTS decided_by TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ux_shop_agent_approvals_nonce
    ON shop_agent_approvals (nonce) WHERE nonce IS NOT NULL;

-- 用户偏好（预算 / 尺码 / 口味等长期记忆）
CREATE TABLE IF NOT EXISTS shop_agent_preferences (
    owner       TEXT NOT NULL,
    tenant      TEXT,
    key         TEXT NOT NULL,
    value       JSONB NOT NULL DEFAULT '{}'::jsonb,
    source      TEXT NOT NULL DEFAULT 'inferred',
    confidence  REAL NOT NULL DEFAULT 0.7,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, key)
);
CREATE INDEX IF NOT EXISTS ix_shop_agent_tool_calls_sid ON shop_agent_tool_calls (session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_shop_agent_preferences_tenant ON shop_agent_preferences (tenant);
CREATE INDEX IF NOT EXISTS ix_shop_agent_messages_sid ON shop_agent_messages (session_id, seq);
CREATE INDEX IF NOT EXISTS ix_shop_agent_run_events_run ON shop_agent_run_events (run_id, seq);
CREATE INDEX IF NOT EXISTS ix_shop_agent_tool_calls_run ON shop_agent_tool_calls (run_id);
CREATE INDEX IF NOT EXISTS ix_shop_agent_sessions_updated ON shop_agent_sessions (updated_at DESC);
"""


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: Any) -> Any:
    if value is None:
        return None
    return json.loads(value) if isinstance(value, str) else value


class SqlStore:
    def __init__(
        self, dsn: str, min_size: int = 1, max_size: int = 8, owner_check: bool = True
    ) -> None:
        try:
            import asyncpg  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise ImportError("需要安装: pip install 'wantobuy-shop-agent[postgres]'") from exc
        self.dsn = dsn.replace("+asyncpg", "").replace("+psycopg2", "")
        self.min_size = min_size
        self.max_size = max_size
        self.owner_check = owner_check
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

    # ---------- SessionStore ----------
    def _assert_owner(self, session_id: str, stored: str | None, owner: str | None) -> None:
        assert_owner(session_id, stored, owner, self.owner_check)

    async def load(self, session_id: str, owner: str | None = None) -> list[Message]:
        pool = await self._ensure()
        if owner:
            stored = await pool.fetchval(
                "SELECT owner FROM shop_agent_sessions WHERE session_id = $1", session_id
            )
            self._assert_owner(session_id, stored, owner)
        rows = await pool.fetch(
            "SELECT payload FROM shop_agent_messages WHERE session_id = $1 ORDER BY seq",
            session_id,
        )
        return [Message.from_dict(_loads(row["payload"])) for row in rows]

    async def append(
        self,
        session_id: str,
        messages: list[Message],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        if not messages:
            return
        pool = await self._ensure()
        title = next((m.content[:30] for m in messages if m.role == "user" and m.content), "")
        async with pool.acquire() as conn:
            async with conn.transaction():
                stored = await conn.fetchval(
                    "SELECT owner FROM shop_agent_sessions WHERE session_id = $1 FOR UPDATE",
                    session_id,
                )
                self._assert_owner(session_id, stored, owner)
                await conn.execute(
                    """
                    INSERT INTO shop_agent_sessions (session_id, title, tenant, owner, updated_at)
                    VALUES ($1, $2, $3, $4, now())
                    ON CONFLICT (session_id) DO UPDATE
                       SET updated_at = now(),
                           tenant = COALESCE(EXCLUDED.tenant, shop_agent_sessions.tenant),
                           owner = COALESCE(shop_agent_sessions.owner, EXCLUDED.owner),
                           title = CASE WHEN shop_agent_sessions.title = ''
                                        THEN EXCLUDED.title
                                        ELSE shop_agent_sessions.title END
                    """,
                    session_id,
                    title,
                    tenant,
                    owner,
                )
                await conn.executemany(
                    "INSERT INTO shop_agent_messages (session_id, payload) VALUES ($1, $2::jsonb)",
                    [(session_id, _dumps(m.to_dict())) for m in messages],
                )

    async def list_sessions(
        self,
        tenant: str | None = None,
        owner: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[SessionMeta]:
        pool = await self._ensure()
        where: list[str] = []
        args: list[Any] = []
        if tenant is not None:
            args.append(tenant)
            where.append(f"tenant = ${len(args)}")
        if owner is not None:
            args.append(owner)
            where.append(f"owner = ${len(args)}")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        args.extend([max(1, int(limit)), max(0, int(offset))])
        rows = await pool.fetch(
            "SELECT session_id, title, tenant, owner, updated_at, "
            "       state_json->>'session_type' AS session_type FROM shop_agent_sessions "
            f"{clause} ORDER BY updated_at DESC LIMIT ${len(args) - 1} OFFSET ${len(args)}",
            *args,
        )
        return [
            SessionMeta(
                session_id=row["session_id"],
                title=row["title"] or "",
                tenant=row["tenant"],
                owner=row["owner"],
                updated_at=row["updated_at"].timestamp() if row["updated_at"] else time.time(),
                session_type=row["session_type"] or "",
            )
            for row in rows
        ]

    async def delete(self, session_id: str, owner: str | None = None) -> None:
        pool = await self._ensure()
        if owner:
            stored = await pool.fetchval(
                "SELECT owner FROM shop_agent_sessions WHERE session_id = $1", session_id
            )
            self._assert_owner(session_id, stored, owner)
        await pool.execute("DELETE FROM shop_agent_sessions WHERE session_id = $1", session_id)

    async def rename(self, session_id: str, title: str, owner: str | None = None) -> bool:
        pool = await self._ensure()
        if owner:
            stored = await pool.fetchval(
                "SELECT owner FROM shop_agent_sessions WHERE session_id = $1", session_id
            )
            self._assert_owner(session_id, stored, owner)
        result = await pool.execute(
            "UPDATE shop_agent_sessions SET title = $2, updated_at = now() WHERE session_id = $1",
            session_id,
            title,
        )
        return result.endswith(" 1")

    async def prune_tool_traces(self, session_id: str, keep_turns: int = 4) -> int:
        """只保留最近 keep_turns 轮的工具痕迹，删除更早的 tool / 带 tool_calls 的 assistant。

        上下文窗口只回放 2 轮工具痕迹，库里留更多没有意义；用户与最终回答永不删。
        """
        pool = await self._ensure()
        keep = max(1, int(keep_turns))
        result = await pool.execute(
            """
            WITH boundary AS (
                SELECT seq FROM shop_agent_messages
                WHERE session_id = $1 AND payload->>'role' = 'user'
                ORDER BY seq DESC OFFSET $2 LIMIT 1
            )
            DELETE FROM shop_agent_messages m
            USING boundary b
            WHERE m.session_id = $1
              AND m.seq < b.seq
              AND (
                  m.payload->>'role' = 'tool'
                  OR (
                      m.payload->>'role' = 'assistant'
                      AND jsonb_typeof(m.payload->'tool_calls') = 'array'
                      AND jsonb_array_length(m.payload->'tool_calls') > 0
                  )
              )
            """,
            session_id,
            keep - 1,  # 倒数第 keep 个 user 才是保留窗口的起点
        )
        try:
            return int(str(result).rsplit(" ", 1)[-1])
        except (ValueError, IndexError):
            return 0

    # ---------- 执行态快照 ----------
    async def load_state(self, session_id: str) -> dict[str, Any]:
        pool = await self._ensure()
        row = await pool.fetchrow(
            "SELECT state_json FROM shop_agent_sessions WHERE session_id = $1", session_id
        )
        return _loads(row["state_json"]) if row else {}

    async def save_state(
        self,
        session_id: str,
        state: dict[str, Any],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        """整份覆盖执行态快照。

        免模型接口（结算 / 客服会话）只写 state 不写消息，必须能同时落归属，
        否则这条会话在归属校验里等同于「无主」，任何人都能读到。
        """
        pool = await self._ensure()
        await pool.execute(
            """
            INSERT INTO shop_agent_sessions (session_id, tenant, owner, state_json, updated_at)
            VALUES ($1, $2, $3, $4::jsonb, now())
            ON CONFLICT (session_id) DO UPDATE
               SET state_json = EXCLUDED.state_json, updated_at = now(),
                   tenant = COALESCE(EXCLUDED.tenant, shop_agent_sessions.tenant),
                   owner = COALESCE(shop_agent_sessions.owner, EXCLUDED.owner)
            """,
            session_id,
            tenant,
            owner,
            _dumps(state),
        )

    # ---------- TracePort / RunStorePort ----------
    async def record(self, session_id: str, run_id: str, event: dict[str, Any]) -> None:
        pool = await self._ensure()
        await pool.execute(
            "INSERT INTO shop_agent_run_events (run_id, session_id, event) VALUES ($1, $2, $3::jsonb)",
            run_id,
            session_id,
            _dumps(event),
        )

    async def start(self, run_id: str, session_id: str) -> None:
        """开流占位：先写 running，进程崩溃后这条记录仍可查（不会凭空消失）。"""
        pool = await self._ensure()
        await pool.execute(
            """
            INSERT INTO shop_agent_runs (run_id, session_id, status, updated_at)
            VALUES ($1, $2, 'running', now())
            ON CONFLICT (run_id) DO UPDATE SET status = 'running', updated_at = now()
            """,
            run_id,
            session_id,
        )

    async def finish(self, run_id: str, status: str = "done") -> None:
        """收尾写最终状态；崩溃时不会执行，记录会停在 running。"""
        pool = await self._ensure()
        await pool.execute(
            "UPDATE shop_agent_runs SET status = $2, updated_at = now() WHERE run_id = $1",
            run_id,
            status,
        )

    async def save(self, run_id: str, session_id: str, events: list[dict[str, Any]]) -> None:
        pool = await self._ensure()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO shop_agent_runs (run_id, session_id, status, updated_at)
                    VALUES ($1, $2, 'done', now())
                    ON CONFLICT (run_id) DO UPDATE SET status = 'done', updated_at = now()
                    """,
                    run_id,
                    session_id,
                )
                await conn.executemany(
                    "INSERT INTO shop_agent_run_events (run_id, session_id, event) VALUES ($1, $2, $3::jsonb)",
                    [(run_id, session_id, _dumps(e)) for e in events],
                )

    async def load_run(self, run_id: str) -> list[dict[str, Any]]:
        """运行事件（trace 重放）。注意与 SessionStore.load(消息) 区分。"""
        pool = await self._ensure()
        rows = await pool.fetch(
            "SELECT event FROM shop_agent_run_events WHERE run_id = $1 ORDER BY seq", run_id
        )
        return [_loads(row["event"]) for row in rows]

    async def list_runs(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """某个会话的历次运行（按时间倒序），用于前端展示与回放入口。"""
        pool = await self._ensure()
        rows = await pool.fetch(
            "SELECT run_id, status, plan, budget, created_at, updated_at FROM shop_agent_runs "
            "WHERE session_id = $1 ORDER BY created_at DESC LIMIT $2",
            session_id,
            max(1, int(limit)),
        )
        return [
            {
                "run_id": row["run_id"],
                "status": row["status"],
                "plan": _loads(row["plan"]),
                "budget": _loads(row["budget"]),
                "created_at": row["created_at"].timestamp() if row["created_at"] else None,
                "updated_at": row["updated_at"].timestamp() if row["updated_at"] else None,
            }
            for row in rows
        ]

    async def load_events(self, run_id: str) -> list[dict[str, Any]]:
        return await self.load_run(run_id)

    # ---------- LedgerPort ----------
    async def record_tool_call(
        self,
        run_id: str,
        session_id: str,
        name: str,
        args: dict[str, Any],
        ok: bool,
        latency_ms: int,
        error: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        pool = await self._ensure()
        # 幂等键来自工具入参；重复提交时靠唯一索引兜住（ON CONFLICT 不抛）
        key = idempotency_key or str((args or {}).get("idempotency_key") or "") or None
        await pool.execute(
            """
            INSERT INTO shop_agent_tool_calls
                (run_id, session_id, name, arguments, ok, latency_ms, error,
                 idempotency_key, status, finished_at)
            VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7, $8, $9, now())
            ON CONFLICT (session_id, idempotency_key) WHERE idempotency_key IS NOT NULL
            DO NOTHING
            """,
            run_id,
            session_id,
            name,
            _dumps(args or {}),
            ok,
            latency_ms,
            error,
            key,
            "succeeded" if ok else "failed",
        )

    async def find_tool_call(self, session_id: str, idempotency_key: str) -> dict[str, Any] | None:
        """按幂等键回查：工具侧据此判断"这单是不是已经提交过了"。"""
        if not idempotency_key:
            return None
        pool = await self._ensure()
        row = await pool.fetchrow(
            "SELECT id, name, ok, status, error, latency_ms, arguments, created_at, finished_at "
            "FROM shop_agent_tool_calls WHERE session_id = $1 AND idempotency_key = $2",
            session_id,
            idempotency_key,
        )
        if row is None:
            return None
        return {
            "id": row["id"],
            "name": row["name"],
            "ok": row["ok"],
            "status": row["status"],
            "error": row["error"],
            "latency_ms": row["latency_ms"],
            "arguments": _loads(row["arguments"]),
            "created_at": row["created_at"].timestamp() if row["created_at"] else None,
            "finished_at": row["finished_at"].timestamp() if row["finished_at"] else None,
        }

    # ---------- 任务与审批 ----------
    async def save_task(
        self,
        run_id: str,
        session_id: str,
        status: str = "running",
        plan: Any = None,
        budget: Any = None,
    ) -> None:
        pool = await self._ensure()
        await pool.execute(
            """
            INSERT INTO shop_agent_runs (run_id, session_id, status, plan, budget, updated_at)
            VALUES ($1, $2, $3, $4::jsonb, $5::jsonb, now())
            ON CONFLICT (run_id) DO UPDATE
               SET status = EXCLUDED.status,
                   plan = COALESCE(EXCLUDED.plan, shop_agent_runs.plan),
                   budget = COALESCE(EXCLUDED.budget, shop_agent_runs.budget),
                   updated_at = now()
            """,
            run_id,
            session_id,
            status,
            _dumps(plan) if plan is not None else None,
            _dumps(budget) if budget is not None else None,
        )

    async def upsert_step(
        self,
        run_id: str,
        step_key: str,
        idx: int = 0,
        title: str = "",
        status: str = "pending",
        output: Any = None,
    ) -> None:
        """step_key 幂等：断点续跑时重复写入不会产生第二条。"""
        pool = await self._ensure()
        await pool.execute(
            """
            INSERT INTO shop_agent_task_steps (run_id, step_key, idx, title, status, output, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb, now())
            ON CONFLICT (run_id, step_key) DO UPDATE
               SET status = EXCLUDED.status, output = EXCLUDED.output, updated_at = now()
            """,
            run_id,
            step_key,
            idx,
            title,
            status,
            _dumps(output) if output is not None else None,
        )

    async def load_task(self, run_id: str) -> dict[str, Any]:
        pool = await self._ensure()
        run = await pool.fetchrow(
            "SELECT run_id, session_id, status, plan, budget FROM shop_agent_runs WHERE run_id = $1",
            run_id,
        )
        steps = await pool.fetch(
            "SELECT step_key, idx, title, status, output FROM shop_agent_task_steps "
            "WHERE run_id = $1 ORDER BY idx, step_key",
            run_id,
        )
        if run is None:
            return {}
        return {
            "run_id": run["run_id"],
            "session_id": run["session_id"],
            "status": run["status"],
            "plan": _loads(run["plan"]),
            "budget": _loads(run["budget"]),
            "steps": [
                {
                    "step_key": s["step_key"],
                    "idx": s["idx"],
                    "title": s["title"],
                    "status": s["status"],
                    "output": _loads(s["output"]),
                }
                for s in steps
            ],
        }

    async def save_approval(
        self,
        approval_id: str,
        run_id: str | None,
        kind: str,
        title: str = "",
        payload: dict[str, Any] | None = None,
        status: str = "pending",
        nonce: str | None = None,
        owner: str | None = None,
        expires_in: int | None = None,
    ) -> None:
        pool = await self._ensure()
        await pool.execute(
            """
            INSERT INTO shop_agent_approvals
                (approval_id, run_id, kind, title, payload, status, nonce, owner, expires_at)
            VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8,
                    CASE WHEN $9::int IS NULL THEN NULL
                         ELSE now() + make_interval(secs => $9::int) END)
            ON CONFLICT (approval_id) DO NOTHING
            """,
            approval_id,
            run_id,
            kind,
            title,
            _dumps(payload or {}),
            status,
            nonce,
            owner,
            expires_in,
        )

    async def get_approval_by_nonce(self, nonce: str, owner: str | None = None) -> dict[str, Any] | None:
        """按一次性令牌取审批：归属不符或已过期都返回 None（过期会顺手落状态）。"""
        if not nonce:
            return None
        pool = await self._ensure()
        row = await pool.fetchrow(
            "SELECT approval_id, run_id, kind, title, payload, status, owner, created_at, "
            "       expires_at, decided_at FROM shop_agent_approvals WHERE nonce = $1",
            nonce,
        )
        if row is None:
            return None
        if owner and row["owner"] and row["owner"] != owner:
            return None
        expires_at = row["expires_at"]
        if expires_at is not None and row["status"] == "pending" and expires_at.timestamp() < time.time():
            await pool.execute(
                "UPDATE shop_agent_approvals SET status = 'expired', decided_at = now() "
                "WHERE approval_id = $1 AND status = 'pending'",
                row["approval_id"],
            )
            return None
        if row["status"] in ("expired",):
            return None
        return {
            "approval_id": row["approval_id"],
            "run_id": row["run_id"],
            "kind": row["kind"],
            "title": row["title"],
            "payload": _loads(row["payload"]),
            "status": row["status"],
            "owner": row["owner"],
            "expires_at": expires_at.timestamp() if expires_at else None,
            "decided_at": row["decided_at"].timestamp() if row["decided_at"] else None,
        }

    async def decide_approval(
        self, approval_id: str, status: str, decided_by: str | None = None
    ) -> bool:
        pool = await self._ensure()
        result = await pool.execute(
            "UPDATE shop_agent_approvals SET status = $2, decided_at = now(), "
            "       decided_by = COALESCE($3, decided_by) "
            "WHERE approval_id = $1 AND status = 'pending'",
            approval_id,
            status,
            decided_by,
        )
        return result.endswith(" 1")

    # ---------- 用户偏好 ----------
    async def save_preference(
        self,
        owner: str,
        key: str,
        value: Any,
        tenant: str | None = None,
        source: str = "inferred",
        confidence: float = 0.7,
    ) -> None:
        pool = await self._ensure()
        await pool.execute(
            """
            INSERT INTO shop_agent_preferences (owner, tenant, key, value, source, confidence, updated_at)
            VALUES ($1, $2, $3, $4::jsonb, $5, $6, now())
            ON CONFLICT (owner, key) DO UPDATE
               SET value = EXCLUDED.value,
                   tenant = COALESCE(EXCLUDED.tenant, shop_agent_preferences.tenant),
                   source = EXCLUDED.source,
                   confidence = EXCLUDED.confidence,
                   updated_at = now()
            """,
            owner,
            tenant,
            key,
            _dumps(value),
            source,
            confidence,
        )

    async def load_preferences(self, owner: str) -> dict[str, Any]:
        """返回 {key: value}，供 prompt 组装时注入个性化信息。"""
        pool = await self._ensure()
        rows = await pool.fetch(
            "SELECT key, value FROM shop_agent_preferences WHERE owner = $1", owner
        )
        return {row["key"]: _loads(row["value"]) for row in rows}

    async def delete_preference(self, owner: str, key: str) -> None:
        pool = await self._ensure()
        await pool.execute(
            "DELETE FROM shop_agent_preferences WHERE owner = $1 AND key = $2", owner, key
        )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
