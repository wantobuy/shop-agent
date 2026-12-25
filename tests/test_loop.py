
from shop_agent import (
    Done,
    FunctionToolSource,
    SessionStarted,
    ShopAgent,
    ToolEnd,
    ToolStart,
    tool,
)
from shop_agent.core.context import ExecutionContext
from shop_agent.core.contextbuild.builder import ContextBuilder
from shop_agent.core.contextbuild.prompt import PromptStack
from shop_agent.core.ports import Ports
from shop_agent.testing import ai_text, ai_tool, scripted

calls: list[dict] = []


@tool(name="echo", description="回显参数")
def echo(args):
    calls.append(args)
    return {"echo": args}


async def test_tool_roundtrip_event_order():
    calls.clear()
    agent = ShopAgent(
        llm=scripted(ai_tool("echo", {"x": 1}), ai_text("完成")),
        tools=FunctionToolSource(echo),
    )
    events = [event async for event in agent.stream("s1", "hi")]

    assert isinstance(events[0], SessionStarted)
    assert events[0].session_id == "s1"
    assert isinstance(events[1], ToolStart)
    assert isinstance(events[2], ToolEnd)
    assert events[2].ok is True
    assert isinstance(events[-1], Done)
    assert events[-1].reason == "stop"
    assert calls == [{"x": 1}]


async def test_tool_only_max_turns_falls_back_to_synthesis():
    """工具轮次用尽、没有任何文字时，补一次无工具总结，不能直接判失败。"""
    calls.clear()
    agent = ShopAgent(
        llm=scripted(ai_tool("echo", {"x": 1}), ai_text("基于结果总结")),
        tools=FunctionToolSource(echo),
        max_turns=1,
    )
    events = [event async for event in agent.stream("s-synth", "查一下")]

    text = "".join(e.text for e in events if hasattr(e, "text"))
    assert "基于结果总结" in text
    assert isinstance(events[-1], Done) and events[-1].reason == "stop"
    assert calls == [{"x": 1}]


async def test_tool_error_does_not_break_loop():
    @tool(name="boom", description="总是失败")
    def boom(args):
        raise RuntimeError("kaboom")

    agent = ShopAgent(
        llm=scripted(ai_tool("boom"), ai_text("换个方式回答")),
        tools=FunctionToolSource(boom),
    )
    events = [event async for event in agent.stream("s2", "hi")]
    ends = [e for e in events if isinstance(e, ToolEnd)]
    assert ends and ends[0].ok is False
    assert "kaboom" in (ends[0].error or "")
    assert isinstance(events[-1], Done)


async def test_store_persists_history():
    agent = ShopAgent(llm=scripted(ai_text("a"), ai_text("b")), store="memory")
    await agent.invoke("s3", "第一句")
    await agent.invoke("s3", "第二句")
    history = await agent.store.load("s3")
    assert [m.role for m in history] == ["user", "assistant", "user", "assistant"]
    assert history[0].content == "第一句"


async def test_file_store(tmp_path):
    agent = ShopAgent(llm=scripted(ai_text("ok")), store=f"file://{tmp_path}")
    await agent.invoke("f1", "你好")
    history = await agent.store.load("f1")
    assert history[1].content == "ok"


async def test_tool_trace_persisted_and_reused():
    """工具痕迹落库，下一轮重建历史时能带回去（且配对完整）。"""
    calls.clear()
    agent = ShopAgent(
        llm=scripted(ai_tool("echo", {"x": 1}), ai_text("查到 1 条"), ai_text("根据上一轮结果回答")),
        tools=FunctionToolSource(echo),
    )
    await agent.invoke("s-trace", "第一次问")
    history = await agent.store.load("s-trace")
    assert [m.role for m in history] == ["user", "assistant", "tool", "assistant"]
    assert history[1].tool_calls[0]["name"] == "echo"
    assert history[2].tool_call_id == history[1].tool_calls[0]["id"]

    await agent.invoke("s-trace", "第二次问")
    # 重建历史时带上了工具痕迹
    built = ContextBuilder(PromptStack(["sys"])).build(ExecutionContext(session_id="s-trace"), history, "第二次问")
    assert any(m.type == "tool" for m in built.messages)
    assert calls == [{"x": 1}]  # 第二轮没有重复调用工具


async def test_crash_mid_stream_keeps_tool_trace():
    """客户端收到 ToolEnd 就断开（等价崩溃）：已完成工具痕迹已落库，可直接复用。"""
    calls.clear()
    agent = ShopAgent(
        llm=scripted(ai_tool("echo", {"x": 1}), ai_text("第一次回答"), ai_text("重发后的回答")),
        tools=FunctionToolSource(echo),
    )
    agen = agent.stream("s-crash", "帮我查")
    async for event in agen:
        if isinstance(event, ToolEnd):
            break
    await agen.aclose()

    history = await agent.store.load("s-crash")
    assert [m.role for m in history] == ["user", "assistant", "tool"]
    assert history[2].tool_call_id == history[1].tool_calls[0]["id"]
    assert "echo" in history[2].content

    await agent.invoke("s-crash", "帮我查")
    assert [m.role for m in await agent.store.load("s-crash")] == [
        "user", "assistant", "tool", "user", "assistant",
    ]
    assert calls == [{"x": 1}]  # 重发没有再执行一次工具


async def test_crash_before_answer_marks_interrupted():
    """崩在用户消息之后：下一轮先补中断标记，历史保持 user/assistant 交替。"""
    agent = ShopAgent(llm=scripted(ai_text("慢答"), ai_text("补答")), store="memory")
    agen = agent.stream("s-crash2", "在吗")
    await agen.__anext__()  # 首个文本增量后断开，等价进程崩溃
    await agen.aclose()
    assert [m.role for m in await agent.store.load("s-crash2")] == ["user"]

    await agent.invoke("s-crash2", "在吗")
    history = await agent.store.load("s-crash2")
    assert [m.role for m in history] == ["user", "assistant", "user", "assistant"]
    assert "中断" in history[1].content


async def test_run_marked_running_then_finished():
    """开流先占位 running，正常结束改 done；崩溃时停在 running 可被外部发现。"""

    class FakeRuns:
        def __init__(self) -> None:
            self.rows: dict[str, str] = {}

        async def start(self, run_id: str, session_id: str) -> None:
            self.rows[run_id] = "running"

        async def finish(self, run_id: str, status: str = "done") -> None:
            self.rows[run_id] = status

        async def save(self, run_id: str, session_id: str, events: list) -> None:
            return None

        async def load(self, run_id: str) -> list:
            return []

    runs = FakeRuns()
    agent = ShopAgent(
        llm=scripted(ai_tool("echo", {"x": 1}), ai_text("完成")),
        tools=FunctionToolSource(echo),
        ports=Ports(run_store=runs),
    )
    agen = agent.stream("s-run", "查一下")
    async for event in agen:
        if isinstance(event, ToolEnd):
            break
    await agen.aclose()
    assert list(runs.rows.values()) == ["running"]  # 崩溃：停在 running

    await agent.invoke("s-run", "查一下")
    assert list(runs.rows.values()) == ["running", "done"]  # 新 run 正常收尾


async def test_orphan_tool_call_is_patched():
    """历史里只有 tool_calls 没有结果时补占位，避免接口 400。"""
    from langchain_core.messages import AIMessage, HumanMessage

    from shop_agent.core.contextbuild.builder import _sanitize_tool_pairs

    msgs = [
        HumanMessage(content="q"),
        AIMessage(content="", tool_calls=[{"id": "c1", "name": "echo", "args": {}}]),
        HumanMessage(content="q2"),
    ]
    out = _sanitize_tool_pairs(msgs)
    assert [m.type for m in out] == ["human", "ai", "tool", "human"]
    assert out[2].tool_call_id == "c1"
