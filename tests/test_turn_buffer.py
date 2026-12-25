"""TurnManager 事件缓冲：溢出后跟随者不能静默停住。"""
from __future__ import annotations

from shop_agent.hosts.fastapi.turns import Turn, TurnManager


async def test_follow_returns_all_without_overflow():
    manager = TurnManager(buffer_limit=10)
    turn = Turn(session_id="s1")
    for i in range(3):
        manager._emit(turn, {"type": "text.delta", "text": str(i)})
    turn.finished = True

    frames = [frame async for frame in manager.follow(turn, done_frame=False)]

    assert len(frames) == 3
    assert '"2"' in frames[-1]


async def test_follow_continues_after_buffer_overflow():
    manager = TurnManager(buffer_limit=3)
    turn = Turn(session_id="s2")
    for i in range(10):
        manager._emit(turn, {"type": "text.delta", "text": str(i)})
    turn.finished = True

    # start=3 模拟已经读到第 3 条的慢跟随者；buffer 已裁到 7..9
    frames = [frame async for frame in manager.follow(turn, start=3, done_frame=False)]

    assert len(frames) == 3
    assert '"9"' in frames[-1]
