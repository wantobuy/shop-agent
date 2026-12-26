"""存储工厂：用一行字符串描述介质，降低接入成本。

    memory
    file://./data/sessions
    redis://127.0.0.1:6379/0                     （需要 wantobuy-shop-agent[redis]）
    postgres://user:pass@host/db                 （需要 wantobuy-shop-agent[postgres]）
    postgres://...|redis://127.0.0.1:6379/0      （PG 权威 + Redis 热缓存）
"""
from __future__ import annotations

from .base import (
    Message,
    SessionMeta,
    SessionOwnershipError,
    SessionStore,
    StatefulStore,
    assert_owner,
    has_state,
    new_session_id,
)
from .cached import CachedStore
from .file import FileStore
from .memory import MemoryStore

__all__ = [
    "CachedStore",
    "FileStore",
    "MemoryStore",
    "Message",
    "SessionMeta",
    "SessionOwnershipError",
    "SessionStore",
    "StatefulStore",
    "assert_owner",
    "has_state",
    "make_store",
    "new_session_id",
]


def make_store(spec: str | None, owner_check: bool = True):
    spec = (spec or "memory").strip()
    # "权威|缓存"：左边是会话权威存储，右边是 Redis 热缓存
    if "|" in spec:
        primary_spec, cache_spec = (part.strip() for part in spec.split("|", 1))
        return CachedStore(make_store(primary_spec, owner_check), cache_spec)
    if spec == "memory":
        return MemoryStore(owner_check)
    if spec.startswith("file://"):
        return FileStore(spec[len("file://"):], owner_check)
    if spec.startswith("redis://"):
        from .redis_store import RedisStore  # 延迟导入，避免轻量场景强依赖

        return RedisStore(spec, owner_check=owner_check)
    if spec.startswith(("postgres://", "postgresql://")):
        from .sql_store import SqlStore

        return SqlStore(spec, owner_check=owner_check)
    raise ValueError(f"unsupported store spec: {spec!r}")
