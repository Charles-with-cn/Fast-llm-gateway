"""非 DomainError 逃逸修复回归：Adapter 全量归一化、空 Key 前置报错、gate_stream 防御层、端到端重试/fallback 留痕、断流终态口径。"""
from __future__ import annotations

import json

import httpx
import pytest

from fast_llm_gateway.api.normalizers import chat_completions as chat_norm
from fast_llm_gateway.core.config import EndpointCfg, ProviderCfg
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.events import ContentDelta, Done, ErrorEvent, MessageStart, TerminalState
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role
from fast_llm_gateway.gateway.streaming import StreamTerminal, gate_stream
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter


def _make_adapter(handler=None, *, api_key_env: str = "TEST_FAKE_KEY") -> OpenAICompatibleAdapter:  # type: ignore[no-untyped-def]
    """用 MockTransport 构造 Adapter（零真实网络）。"""
    caps = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], streaming=True)
    provider = ProviderCfg(
        name="fake-a", base_url="http://fake", api_key_env=api_key_env,
        endpoints=[EndpointCfg(model="model-x")],
    )
    return OpenAICompatibleAdapter(
        name="fake-a/model-x", capabilities=caps, provider=provider, model="model-x",
        transport=httpx.MockTransport(handler) if handler else None,
    )


async def test_protocol_error_normalized_to_domain_error(monkeypatch):
    """验证传输异常归一化：httpx LocalProtocolError → DomainError（传输层码），非裸异常穿透。"""
    monkeypatch.setenv("TEST_FAKE_KEY", "sk-x")

    def handler(request):  # type: ignore[no-untyped-def]
        raise httpx.LocalProtocolError("Illegal header value")

    adapter = _make_adapter(handler)
    with pytest.raises(DomainError) as exc_info:
        async for _ in adapter.chat_stream(_req()):
            pass
    assert exc_info.value.code is ErrorCode.CONNECT_ERROR
    assert exc_info.value.layer is Layer.TRANSPORT


async def test_missing_api_key_named_in_error():
    """验证空 API Key 前置报错：DomainError 且 message 含缺失的环境变量名。"""
    adapter = _make_adapter(api_key_env="DEFINITELY_MISSING_KEY")
    with pytest.raises(DomainError) as exc_info:
        async for _ in adapter.chat_stream(_req()):
            pass
    assert exc_info.value.code is ErrorCode.AUTH_FAILED
    assert "DEFINITELY_MISSING_KEY" in exc_info.value.message


async def test_gate_stream_normalizes_foreign_exception():
    """验证 gate_stream 防御层：首事件前裸异常 → DomainError 上抛；首事件后 → ErrorEvent + 终态 FAILED。"""

    async def pre_chunk_fail():  # type: ignore[no-untyped-def]
        """首事件前抛裸异常的假流。"""
        raise ValueError("boom")
        yield  # pragma: no cover - 形式上的 async generator

    terminal = StreamTerminal()
    with pytest.raises(DomainError) as exc_info:
        async for _ in gate_stream(pre_chunk_fail(), 30.0, terminal):
            pass
    assert exc_info.value.code is ErrorCode.INTERNAL
    assert terminal.state is None  # 首 chunk 前不占终态，交引擎重试/fallback

    async def mid_stream_fail():  # type: ignore[no-untyped-def]
        """内容事件流出后抛裸异常的假流。"""
        yield MessageStart(resolved_model="fake-a/model-x")
        yield ContentDelta(text="he")
        raise ValueError("boom")

    terminal = StreamTerminal()
    events = [event async for event in gate_stream(mid_stream_fail(), 30.0, terminal)]
    assert isinstance(events[-1], ErrorEvent)
    assert events[-1].code == ErrorCode.INTERNAL.value
    assert terminal.state is TerminalState.FAILED


async def test_end_to_end_exhaustion_emits_sse_error(make_engine, make_entry, chat_req, no_real_wait):
    """验证端到端：首 chunk 前传输 DomainError 经重试/fallback 全失败 → 每跳 attempt 留痕 + SSE error 帧 + [DONE]。"""
    error = DomainError(ErrorCode.TIMEOUT, "connect timeout", layer=Layer.TRANSPORT)
    engine, repo, _ = make_engine([
        make_entry("fake-a/model-x", [error]),
        make_entry("fake-b/model-y", [error]),
    ])
    frames = [frame async for frame in chat_norm.to_sse(engine.chat_stream(chat_req))]
    assert any(frame.startswith("event: error") for frame in frames)
    assert frames[-1] == "data: [DONE]\n\n"
    assert len(repo.attempts) >= 2  # 重试 + fallback 每跳留痕


def _req() -> ChatRequest:
    """构造最小 Chat 领域请求。"""
    return ChatRequest(
        request_id="req_escape",
        requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
    )


async def test_truncated_after_content_emits_error_event(make_engine, make_entry, chat_req, no_real_wait):
    """验证断流已流出：内容流出后无 Done 耗尽 → ErrorEvent(upstream_truncated)，终态 FAILED。"""
    script = [[MessageStart(resolved_model="fake-a/model-x"), ContentDelta(text="he")]]
    engine, repo, _ = make_engine([make_entry("fake-a/model-x", script)])
    events = [event async for event in engine.chat_stream(chat_req)]
    assert isinstance(events[-1], ErrorEvent)
    assert events[-1].code == "upstream_truncated"
    assert repo.records[0].terminal_state == "failed"


async def test_truncated_before_content_raises_retryable():
    """验证断流未流出：无内容事件直接耗尽 → UPSTREAM_TRUNCATED 上抛（可重试分类），不占终态。"""

    async def stream():  # type: ignore[no-untyped-def]
        """只有 MessageStart 就耗尽的断流假流。"""
        yield MessageStart(resolved_model="fake-a/model-x")

    terminal = StreamTerminal()
    with pytest.raises(DomainError) as exc_info:
        async for _ in gate_stream(stream(), 30.0, terminal):
            pass
    assert exc_info.value.code is ErrorCode.UPSTREAM_TRUNCATED
    assert exc_info.value.retryable is True  # 可重试分类：交引擎重试/fallback
    assert terminal.state is None


async def test_done_marker_synthesizes_terminal():
    """验证 chat 流 [DONE] 无 finish chunk：Adapter 合成 Done(stop)，gate 终态 COMPLETED 不误判断流。"""
    # 只有内容 chunk、无 finish_reason chunk，协议以 [DONE] 收尾
    body = "".join([
        f"data: {json.dumps({'choices': [{'delta': {'content': 'hi'}}]})}\n\n",
        "data: [DONE]\n\n",
    ]).encode("utf-8")
    adapter = _make_adapter(lambda request: httpx.Response(200, content=body), api_key_env="NONEXISTENT_KEY")
    terminal = StreamTerminal()
    events = [event async for event in gate_stream(adapter.chat_stream(_req()), 30.0, terminal)]
    assert isinstance(events[-1], Done) and events[-1].finish_reason == "stop"
    assert terminal.state is TerminalState.COMPLETED
