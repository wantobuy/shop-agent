import os

import pytest

from shop_agent import Message
from shop_agent.core.store import CachedStore, SessionOwnershipError, make_store

REDIS_URL = os.getenv("SHOP_AGENT_TEST_REDIS")
PG_URL = os.getenv("SHOP_AGENT_TEST_POSTGRES")


def _msgs() -> list[Message]:
    return [
        Message(role="user", content="你好"),
        Message(role="assistant", content="在的", blocks=[{"kind": "card", "card_type": "product", "data": {}}]),
    ]


@pytest.mark.skipif(not REDIS_URL, reason="设置 SHOP_AGENT_TEST_REDIS 后运行")
async def test_redis_roundtrip():
    store = make_store(REDIS_URL)
    sid = "pytest-redis"
    await store.delete(sid)
    await store.append(sid, _msgs())

    loaded = await store.load(sid)
    assert [m.role for m in loaded] == ["user", "assistant"]
    assert loaded[1].blocks[0]["card_type"] == "product"

    sessions = await store.list_sessions()
    assert any(m.session_id == sid and m.title == "你好" for m in sessions)

    await store.delete(sid)
    assert await store.load(sid) == []
    await store.close()


@pytest.mark.skipif(not PG_URL, reason="设置 SHOP_AGENT_TEST_POSTGRES 后运行")
async def test_postgres_roundtrip():
    store = make_store(PG_URL)
    sid = "pytest-postgres"
    await store.delete(sid)
    await store.append(sid, _msgs())

    loaded = await store.load(sid)
    assert [m.role for m in loaded] == ["user", "assistant"]

    await store.delete(sid)
    assert await store.load(sid) == []
    await store.close()


def test_unknown_store_spec():
    with pytest.raises(ValueError):
        make_store("sqlite:///x")


async def test_owner_check():
    store = make_store("memory")
    await store.append("s-owner", _msgs(), owner="demo:u1")
    assert len(await store.load("s-owner", owner="demo:u1")) == 2
    with pytest.raises(SessionOwnershipError):
        await store.load("s-owner", owner="other:u2")

    # 开发者模式：关掉校验后不限制
    relaxed = make_store("memory", owner_check=False)
    await relaxed.append("s-dev", _msgs(), owner="demo:u1")
    assert len(await relaxed.load("s-dev", owner="other:u2")) == 2


def _trace_history() -> list[Message]:
    """6 轮对话，每轮 1 次工具调用（assistant.tool_calls + tool 两条痕迹）。"""
    msgs: list[Message] = []
    for turn in range(1, 7):
        msgs += [
            Message(role="user", content=f"q{turn}"),
            Message(role="assistant", content="", tool_calls=[{"id": f"c{turn}", "name": "echo", "args": {}}]),
            Message(role="tool", content="result", tool_call_id=f"c{turn}"),
            Message(role="assistant", content=f"a{turn}"),
        ]
    return msgs


@pytest.mark.parametrize("kind", ["memory", "file"])
async def test_prune_tool_traces(kind, tmp_path):
    store = make_store(f"file://{tmp_path}" if kind == "file" else "memory")
    await store.append("s-prune", _trace_history())
    removed = await store.prune_tool_traces("s-prune", keep_turns=2)
    assert removed == 8  # 前 4 轮各 2 条痕迹

    kept = await store.load("s-prune")
    roles = [m.role for m in kept]
    assert roles.count("tool") == 2
    assert roles.count("user") == 6      # 用户消息一条不删
    assert sum(1 for m in kept if m.role == "assistant" and not m.tool_calls) == 6

    assert await store.prune_tool_traces("s-prune", keep_turns=2) == 0  # 幂等
    assert await store.prune_tool_traces("s-prune", keep_turns=10) == 0  # 轮数不足不删


@pytest.mark.skipif(not REDIS_URL, reason="设置 SHOP_AGENT_TEST_REDIS 后运行")
async def test_redis_prune_tool_traces():
    store = make_store(REDIS_URL)
    sid = "pytest-redis-prune"
    await store.delete(sid)
    await store.append(sid, _trace_history())

    assert await store.prune_tool_traces(sid, keep_turns=2) == 8
    kept = await store.load(sid)
    assert [m.role for m in kept].count("tool") == 2
    assert [m.role for m in kept].count("user") == 6
    assert await store.prune_tool_traces(sid, keep_turns=2) == 0

    await store.delete(sid)
    await store.close()


async def test_list_rename_delete_with_owner():
    store = make_store("memory")
    for sid in ("s-1", "s-2", "s-3"):
        await store.append(sid, _msgs(), tenant="demo", owner="demo:u1")

    assert len(await store.list_sessions("demo")) == 3
    assert len(await store.list_sessions("demo", limit=2)) == 2
    assert len(await store.list_sessions("demo", offset=2)) == 1
    assert await store.list_sessions("demo", owner="demo:u2") == []

    assert await store.rename("s-1", "新标题", owner="demo:u1") is True
    assert (await store.list_sessions("demo", owner="demo:u1"))[0].title  # 标题已写入
    with pytest.raises(SessionOwnershipError):
        await store.rename("s-1", "劫持", owner="demo:u2")

    with pytest.raises(SessionOwnershipError):
        await store.delete("s-1", owner="demo:u2")
    await store.delete("s-1", owner="demo:u1")
    assert len(await store.list_sessions("demo")) == 2


@pytest.mark.skipif(not REDIS_URL, reason="设置 SHOP_AGENT_TEST_REDIS 后运行")
async def test_cached_store_invalidates_on_write():
    store = CachedStore(make_store("memory"), REDIS_URL)
    sid = "pytest-cached"
    await store.delete(sid)
    await store.append(sid, _msgs())
    assert len(await store.load(sid)) == 2  # 回灌缓存

    await store.append(sid, [Message(role="user", content="再来")])
    assert len(await store.load(sid)) == 3  # 写后缓存失效，重新从权威读
    await store.delete(sid)
    await store.close()
