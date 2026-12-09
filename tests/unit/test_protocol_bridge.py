"""双协议桥接测试：请求互译、原生优先、api_shape 门控解除、桥接流式端到端。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.api.normalizers import chat_completions as chat_norm
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.domain.messages import (
    ChatRequest,
    Message,
    ResponsesRequest,
    Role,
    ToolDefinition,
)
from fast_llm_gateway.gateway.translate import chat_to_responses, responses_to_chat

from fakes.adapter import FakeAdapter, ok_events

_RESPONSES_ONLY = Capabilities(api_shapes=[ApiShape.RESPONSES])
_CHAT_ONLY = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS])
_DUAL = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS, ApiShape.RESPONSES])


def _responses_req(**kwargs) -> ResponsesRequest:  # type: ignore[no-untyped-def]
    """构造 Responses 领域请求（别名 agent-fast）。"""
    return ResponsesRequest(
        request_id="req_bridge",
        requested_model="agent-fast",
        input=[Message(role=Role.USER, content="hi")],
        **kwargs,
    )


async def test_chat_to_responses_bridge(make_engine, make_entry, chat_req, no_real_wait):
    """225 验证 chat→responses 桥接：chat 请求 + responses-only 端点收到翻译后的 ResponsesRequest。"""
    entries = [make_entry("fake-a/model-x", [ok_events(text="ok")], capabilities=_RESPONSES_ONLY)]
    engine, _repo, _ = make_engine(entries)
    chat_req.temperature = 0.7
    chat_req.max_output_tokens = 64
    result = await engine.chat(chat_req)
    assert result.message.content == "ok"
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    received = adapter.calls[0]
    assert isinstance(received, ResponsesRequest)      # 桥接证据：上游收到翻译后的 ResponsesRequest
    assert received.input == chat_req.messages          # messages 直映为 input
    assert received.instructions is None
    assert received.temperature == 0.7 and received.max_output_tokens == 64
    assert received.request_id == chat_req.request_id


async def test_responses_to_chat_bridge(make_engine, make_entry, no_real_wait):
    """226 验证 responses→chat 桥接：responses 请求 + chat-only 端点收到 ChatRequest（instructions→system 前置）。"""
    entries = [make_entry("fake-a/model-x", [ok_events(text="ok")], capabilities=_CHAT_ONLY)]
    engine, _repo, _ = make_engine(entries)
    req = _responses_req(instructions="be brief")
    result = await engine.responses(req)
    assert result.message.content == "ok"
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    received = adapter.calls[0]
    assert isinstance(received, ChatRequest)
    assert received.messages[0].role is Role.SYSTEM and received.messages[0].content == "be brief"
    assert received.messages[1:] == req.input           # input 列表直映


async def test_native_preferred_over_bridge(make_engine, make_entry, chat_req, no_real_wait, monkeypatch):
    """227 验证原生优先：chat 请求 + 双协议端点走 chat_stream，responses_stream 零调用。"""
    entries = [make_entry("fake-a/model-x", [ok_events(text="ok")], capabilities=_DUAL)]
    engine, _repo, _ = make_engine(entries)
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    counts = {"chat": 0, "responses": 0}
    orig_chat, orig_resp = adapter.chat_stream, adapter.responses_stream

    async def chat_spy(req):  # type: ignore[no-untyped-def]
        """chat_stream 探针：计数后委托原实现。"""
        counts["chat"] += 1
        async for event in orig_chat(req):
            yield event

    async def responses_spy(req):  # type: ignore[no-untyped-def]
        """responses_stream 探针：计数后委托原实现。"""
        counts["responses"] += 1
        async for event in orig_resp(req):
            yield event

    monkeypatch.setattr(adapter, "chat_stream", chat_spy)
    monkeypatch.setattr(adapter, "responses_stream", responses_spy)
    await engine.chat(chat_req)
    assert counts == {"chat": 1, "responses": 0}        # 原生直连，桥接零调用


async def test_api_shape_no_longer_hard_reject(make_engine, make_entry, chat_req):
    """228 验证 api_shape 不再硬拒：仅 responses 端点正常路由 chat 请求；tools 真缺口仍拒（回归）。"""
    entries = [make_entry("fake-a/model-x", [ok_events()], capabilities=_RESPONSES_ONLY)]
    engine, _repo, _ = make_engine(entries)
    decision, _alias = engine._router.resolve(chat_req)
    assert decision.ordered == ["fake-a/model-x"]       # 正常路由，不抛 UNSUPPORTED_CAPABILITY

    caps_no_tools = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], tools=False)
    entries2 = [make_entry("fake-a/model-x", [ok_events()], capabilities=caps_no_tools)]
    engine2, _repo2, _ = make_engine(entries2)
    chat_req.tools = [ToolDefinition(name="t", parameters={})]
    with pytest.raises(DomainError) as exc_info:        # tools 真缺口仍硬拒：无端点可用
        engine2._router.resolve(chat_req)
    assert exc_info.value.code is ErrorCode.ALL_PROVIDERS_EXHAUSTED  # 路由层全拒绝口径（API 边界另映 400 unsupported_capability）


def test_str_input_bridged_to_user_message():
    """229 验证 str input 桥接：responses input:str → chat messages=[user]；instructions→system 前置。"""
    req = ResponsesRequest(
        request_id="req_str", requested_model="agent-fast", input="hello",
        instructions="be kind",
    )
    translated = responses_to_chat(req)
    assert translated.messages == [
        Message(role=Role.SYSTEM, content="be kind"),
        Message(role=Role.USER, content="hello"),
    ]
    # 反向：chat messages 直映为 input（不拆 instructions）
    chat_req = ChatRequest(
        request_id="req_rev", requested_model="agent-fast",
        messages=[Message(role=Role.SYSTEM, content="s"), Message(role=Role.USER, content="u")],
    )
    back = chat_to_responses(chat_req)
    assert back.input == chat_req.messages and back.instructions is None


async def test_bridged_streaming_end_to_end(make_engine, make_entry, chat_req, no_real_wait):
    """230 验证桥接流式端到端：chat 流式 → responses-only 端点 → SSE 事件序列完整（chunk → [DONE]）。"""
    entries = [make_entry("fake-a/model-x", [ok_events(text="hi")], capabilities=_RESPONSES_ONLY)]
    engine, _repo, _ = make_engine(entries)
    frames = [frame async for frame in chat_norm.to_sse(engine.chat_stream(chat_req))]
    body = "".join(frames)
    assert "chat.completion.chunk" in body
    assert "hi" in body
    assert body.rstrip().endswith("data: [DONE]")        # 终结标记完整
