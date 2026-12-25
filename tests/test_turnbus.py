import asyncio

from shop_agent.core.turnbus import LocalTurnBus


async def test_lease_is_exclusive_and_released():
    bus = LocalTurnBus()
    token1 = await bus.acquire("s1", ttl=60)
    assert token1
    assert await bus.acquire("s1", ttl=60) is None     # 已有租约

    assert await bus.renew("s1", "wrong") is False
    assert await bus.renew("s1", token1) is True

    await bus.release("s1", "wrong")                   # 错误 token 不释放
    assert await bus.acquire("s1") is None

    await bus.release("s1", token1)
    assert await bus.acquire("s1") is not None


async def test_lease_expires():
    bus = LocalTurnBus()
    await bus.acquire("s2", ttl=0)
    await asyncio.sleep(0.01)
    assert await bus.acquire("s2") is not None


async def test_event_stream_replay_from_cursor():
    bus = LocalTurnBus()
    id1 = await bus.publish("s3", {"type": "text.delta", "text": "a"})
    id2 = await bus.publish("s3", {"type": "text.delta", "text": "b"})
    id3 = await bus.publish("s3", {"type": "done"})

    all_rows = await bus.read("s3", "0")
    assert [e["type"] for _, e in all_rows] == ["text.delta", "text.delta", "done"]

    after_id1 = await bus.read("s3", id1)
    assert len(after_id1) == 2
    assert after_id1[0][0] == id2 and after_id1[1][0] == id3


async def test_cancel_flag():
    bus = LocalTurnBus()
    assert await bus.is_cancelled("s4") is False
    await bus.cancel("s4")
    assert await bus.is_cancelled("s4") is True
    await bus.clear_cancel("s4")
    assert await bus.is_cancelled("s4") is False


async def test_read_with_unknown_cursor_returns_tail():
    bus = LocalTurnBus()
    await bus.publish("s5", {"type": "done"})
    rows = await bus.read("s5", "not-exist")
    assert len(rows) == 1
