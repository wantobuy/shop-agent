"""AgentEvent -> SSE 帧。

帧格式：`data: {json}\\n\\n`，最后一条固定 `data: [DONE]`，与主流前端解析库兼容。
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

from ...core.protocol import to_wire


def sse_frame(payload: Any) -> str:
    if isinstance(payload, str):
        return f"data: {payload}\n\n"
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def event_stream(agent, session_id: str, text: str, **kwargs: Any) -> AsyncIterator[str]:
    try:
        async for event in agent.stream(session_id, text, **kwargs):
            yield sse_frame(to_wire(event))
    except Exception as exc:  # 流已开始：只能以 error 事件收尾
        yield sse_frame({"type": "error", "code": type(exc).__name__, "message": str(exc)})
    yield sse_frame("[DONE]")
