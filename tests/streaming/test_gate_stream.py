"""流式闸门测试：TTFT 打点、顺序保持、取消传播、终态唯一性与背压。"""
from __future__ import annotations

import time
from typing import AsyncIterator

import pytest

from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.events import (
    ContentDelta,
    Done,
    ErrorEvent,
    MessageStart,
    StreamEvent,
    TerminalState,
    UsageEvent,
)
from fast_llm_gateway.domain.messages import Usage
from fast_llm_gateway.gateway.streaming import StreamTerminal, gate_stream
from fast_llm_gateway.providers.base import collect

from fakes.adapter import ok_events


async def _agen(events: list) -> AsyncIterator[StreamEvent]:  # type: ignore[no-untyped-def]
    """列表转异步事件流；Exception 元素表示中途抛出。"""
    for item in events:
        if isinstance(item, Exception):
            raise item
        yield item


async def test_first_delta_triggers_ttft():
    """验证首个业务 delta 触发 on_ttft 打点。"""
    ttfts: list[float] = []
    terminal = StreamTerminal()
    events = _agen(ok_events())
    stream = gate_stream(events, ttft_timeout=15.0, terminal=terminal, on_ttft=ttfts.append)
    async for _ in stream:
        pass
    assert len(ttfts) == 1
    assert ttfts[0] >= 0.0


async def test_event_order_preserved():
    """验证事件序列经闸门后顺序不变。"""
    source = ok_events(text="abc")
    terminal = StreamTerminal()
    result = [e async for e in gate_stream(_agen(source), 15.0, terminal)]
    assert [type(e) for e in result] == [MessageStart, ContentDelta, UsageEvent, Done]
    assert terminal.state is TerminalState.COMPLETED


async def test_client_disconnect_cancels():
    """验证 GeneratorExit → 终态 CANCELLED 且上游 aclose 被调用。"""
    closed = {"flag": False}

    async def upstream() -> AsyncIterator[StreamEvent]:
        """可观测关闭的上游事件流。"""
        try:
            yield ContentDelta(text="x")
            yield ContentDelta(text="y")
        finally:
            closed["flag"] = True

    terminal = StreamTerminal()
    stream = gate_stream(upstream(), 15.0, terminal)
    await stream.__anext__()       # 拉到第一个事件后调用方断开
    await stream.aclose()          # 触发 GeneratorExit
    assert terminal.state is TerminalState.CANCELLED
    assert closed["flag"] is True  # 上游流被同步关闭


async def test_terminal_unique():
    """验证并发交错下三终态只迁移一次（二次 transition 返回 False）。"""
    terminal = StreamTerminal()
    assert terminal.transition(TerminalState.COMPLETED) is True
    assert terminal.transition(TerminalState.FAILED, "x") is False
    assert terminal.transition(TerminalState.CANCELLED, "y") is False
    assert terminal.state is TerminalState.COMPLETED


async def test_no_retry_after_first_chunk(make_engine, make_entry, chat_req):
    """验证首 chunk 后失败产出 ErrorEvent 终止，engine 不重试。"""
    entries = [make_entry("fake-a/model-x", [[
        MessageStart(resolved_model="fake-a/model-x"),
        ContentDelta(text="partial"),
        DomainError(ErrorCode.CONNECT_ERROR, "mid-stream break", layer=Layer.TRANSPORT),
    ]])]
    engine, _repo, _health = make_engine(entries)
    events = [e async for e in engine.chat_stream(chat_req)]
    adapter = entries[0].adapter
    assert len(adapter.calls) == 1  # 首 chunk 已出：不重试不 fallback
    assert isinstance(events[-1], ErrorEvent)
    assert events[-1].code == ErrorCode.CONNECT_ERROR.value


async def test_backpressure_pull_based():
    """验证慢消费者逐条拉取时生产者不超前产出。"""
    produced = {"count": 0}

    async def upstream() -> AsyncIterator[StreamEvent]:
        """记录产出次数的事件源。"""
        for i in range(5):
            produced["count"] += 1
            yield ContentDelta(text=str(i))

    terminal = StreamTerminal()
    stream = gate_stream(upstream(), 15.0, terminal)
    await stream.__anext__()
    assert produced["count"] == 1  # 拉一条只产一条
    await stream.__anext__()
    assert produced["count"] == 2
    await stream.aclose()


async def test_usage_collected_once():
    """验证 collect 聚合 usage 只计一次。"""
    usage = Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    events = [
        MessageStart(resolved_model="fake-a/model-x"),
        ContentDelta(text="hi"),
        UsageEvent(usage=usage),
        Done(finish_reason="stop"),
    ]
    result = await collect(_agen(events))
    assert result.usage is not None
    assert result.usage.total_tokens == 15
    assert result.usage.prompt_tokens == 10


async def test_ttft_timeout_raises(monkeypatch):
    """验证超 ttft_timeout 抛 TIMEOUT。"""
    ticks = iter([0.0, 100.0])  # 起点 0s，首个 delta 到达时已 100s
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks, 100.0))
    terminal = StreamTerminal()
    stream = gate_stream(_agen([ContentDelta(text="late")]), ttft_timeout=1.0, terminal=terminal)
    with pytest.raises(DomainError) as exc_info:
        async for _ in stream:
            pass
    assert exc_info.value.code is ErrorCode.TIMEOUT
