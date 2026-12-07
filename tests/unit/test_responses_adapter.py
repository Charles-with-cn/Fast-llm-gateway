"""Responses 上游适配测试：SSE 事件映射、工具调用关联、终态/错误/usage 映射、非流式兜底合成、引擎端到端。"""
from __future__ import annotations

import json

import httpx
import pytest

from fast_llm_gateway.core.config import EndpointCfg, ProviderCfg
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.domain.events import (
    ContentDelta,
    Done,
    MessageStart,
    ReasoningDelta,
    ToolCallDelta,
    UsageEvent,
)
from fast_llm_gateway.domain.messages import ResponsesRequest
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter

from fakes.adapter import ok_events


def _sse(events: list[dict | str]) -> bytes:
    """把事件 dict / 原始字符串编码为 SSE 字节流（[DONE] 收尾）。"""
    lines = [e if isinstance(e, str) else json.dumps(e) for e in events]
    return "".join(f"data: {line}\n\n" for line in [*lines, "[DONE]"]).encode("utf-8")


def _make_adapter(handler, *, streaming: bool = True) -> OpenAICompatibleAdapter:  # type: ignore[no-untyped-def]
    """用 MockTransport 构造 Adapter（零真实网络；NONEXISTENT_KEY 由 conftest 默认注入）。"""
    caps = Capabilities(api_shapes=[ApiShape.RESPONSES], streaming=streaming)
    provider = ProviderCfg(
        name="fake-a", base_url="http://fake", api_key_env="NONEXISTENT_KEY",
        endpoints=[EndpointCfg(model="model-x")],
    )
    return OpenAICompatibleAdapter(
        name="fake-a/model-x", capabilities=caps, provider=provider, model="model-x",
        transport=httpx.MockTransport(handler),
    )


def _req() -> ResponsesRequest:
    """构造最小 Responses 领域请求。"""
    return ResponsesRequest(request_id="req_resp", requested_model="agent-fast", input="hi")


def _usage() -> dict:
    """标准 Responses 用量对象。"""
    return {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "input_tokens_details": {"cached_tokens": 3},
        "output_tokens_details": {"reasoning_tokens": 2},
    }


async def _run_sse(events: list[dict | str]) -> list:
    """脚本化 SSE → 领域事件列表。"""
    adapter = _make_adapter(lambda request: httpx.Response(200, content=_sse(events)))
    return [event async for event in adapter.responses_stream(_req())]


async def test_full_text_lifecycle():
    """验证完整文本生命周期：created → delta×2 → completed 映射为 MessageStart/ContentDelta×2/UsageEvent/Done(stop)。"""
    events = await _run_sse([
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.output_text.delta", "delta": "he"},
        {"type": "response.output_text.delta", "delta": "llo"},
        {"type": "response.completed", "response": {"id": "resp_1", "usage": _usage()}},
    ])
    kinds = [type(event) for event in events]
    assert kinds == [MessageStart, ContentDelta, ContentDelta, UsageEvent, Done]
    assert events[0].provider_request_id == "resp_1"
    assert events[0].resolved_model == "fake-a/model-x"
    assert events[1].text + events[2].text == "hello"
    assert events[-1].finish_reason == "stop"


async def test_reasoning_summary_delta():
    """验证思维链主通道：reasoning_summary_text.delta → ReasoningDelta。"""
    events = await _run_sse([
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.reasoning_summary_text.delta", "delta": "hmm"},
        {"type": "response.completed", "response": {"id": "resp_1", "usage": _usage()}},
    ])
    reasoning = [event for event in events if isinstance(event, ReasoningDelta)]
    assert len(reasoning) == 1 and reasoning[0].text == "hmm"


async def test_function_call_two_phase():
    """验证工具调用两阶段关联：output_item.added 登记 + arguments.delta 按 item_id 回填（id/name/index 正确）。"""
    events = await _run_sse([
        {"type": "response.created", "response": {"id": "resp_1"}},
        {
            "type": "response.output_item.added",
            "output_index": 1,
            "item": {"id": "item_1", "type": "function_call", "call_id": "call_1", "name": "get_weather", "arguments": ""},
        },
        {"type": "response.function_call_arguments.delta", "item_id": "item_1", "output_index": 1, "delta": "{\"city\":"},
        {"type": "response.function_call_arguments.delta", "item_id": "item_1", "output_index": 1, "delta": " \"bj\"}"},
        {"type": "response.completed", "response": {"id": "resp_1", "usage": _usage()}},
    ])
    deltas = [event for event in events if isinstance(event, ToolCallDelta)]
    assert len(deltas) == 3
    assert deltas[0].id == "call_1" and deltas[0].name == "get_weather"
    assert all(d.index == 1 for d in deltas)  # index=output_index
    assert deltas[0].arguments_delta == ""    # added 帧无参数
    assert deltas[1].arguments_delta + deltas[2].arguments_delta == '{"city": "bj"}'
    assert events[-1].finish_reason == "tool_calls"  # 见过工具调用 → tool_calls


async def test_incomplete_maps_length():
    """验证 response.incomplete(max_output_tokens) → Done(length) 且带 UsageEvent。"""
    events = await _run_sse([
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.output_text.delta", "delta": "partial"},
        {
            "type": "response.incomplete",
            "response": {"id": "resp_1", "usage": _usage(), "incomplete_details": {"reason": "max_output_tokens"}},
        },
    ])
    assert isinstance(events[-1], Done) and events[-1].finish_reason == "length"
    assert any(isinstance(event, UsageEvent) for event in events)


async def test_failed_maps_rate_limit():
    """验证 response.failed(rate_limit_exceeded) → DomainError 限流码，原始错误对象进 detail。"""
    adapter = _make_adapter(lambda request: httpx.Response(200, content=_sse([
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.failed", "response": {"id": "resp_1", "error": {"code": "rate_limit_exceeded", "message": "slow down", "param": None}}},
    ])))
    with pytest.raises(DomainError) as exc_info:
        async for _ in adapter.responses_stream(_req()):
            pass
    assert exc_info.value.code is ErrorCode.RATE_LIMITED
    assert exc_info.value.detail["upstream_error"]["code"] == "rate_limit_exceeded"


async def test_unknown_events_ignored():
    """验证非封闭集合：未知事件 type 与无 type 行静默忽略，主流程不受影响。"""
    events = await _run_sse([
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.some_future_event", "delta": 123},
        {"foo": "no type at all"},
        {"type": "response.output_text.delta", "delta": "ok"},
        {"type": "response.completed", "response": {"id": "resp_1", "usage": _usage()}},
    ])
    kinds = [type(event) for event in events]
    assert kinds == [MessageStart, ContentDelta, UsageEvent, Done]


async def test_usage_mapping():
    """验证 usage 映射：input/output/total + cached/reasoning 细目四值正确。"""
    events = await _run_sse([
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.completed", "response": {"id": "resp_1", "usage": _usage()}},
    ])
    usage = next(event for event in events if isinstance(event, UsageEvent)).usage
    assert usage.prompt_tokens == 10
    assert usage.completion_tokens == 5
    assert usage.total_tokens == 15
    assert usage.cached_tokens == 3
    assert usage.reasoning_tokens == 2


async def test_once_fallback_synthesis():
    """验证非流式兜底（streaming=false）：全量响应合成事件序列（含 reasoning item 与 function_call item）。"""
    body = {
        "id": "resp_1",
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "think"}]},
            {"type": "message", "content": [{"type": "output_text", "text": "answer"}]},
            {"type": "function_call", "call_id": "call_1", "name": "f", "arguments": "{}"},
        ],
        "usage": _usage(),
    }
    adapter = _make_adapter(lambda request: httpx.Response(200, json=body), streaming=False)
    events = [event async for event in adapter.responses_stream(_req())]
    kinds = [type(event) for event in events]
    assert kinds == [MessageStart, ReasoningDelta, ContentDelta, ToolCallDelta, UsageEvent, Done]
    assert events[1].text == "think" and events[2].text == "answer"
    assert events[-1].finish_reason == "tool_calls"


async def test_engine_responses_end_to_end(make_engine, make_entry, no_real_wait):
    """验证引擎端到端：Responses 能力端点经 engine.responses() 非流式聚合为 AssistantResult。"""
    caps = Capabilities(api_shapes=[ApiShape.RESPONSES])
    engine, repo, _ = make_engine([
        make_entry("fake-a/model-x", [ok_events(text="hello")], capabilities=caps),
        make_entry("fake-b/model-y", [ok_events(text="hello")], capabilities=caps),
    ])
    req = ResponsesRequest(request_id="req_e2e", requested_model="agent-fast", input="hi")
    result = await engine.responses(req)
    assert result.message.content == "hello"
    assert result.finish_reason == "stop"
    assert result.usage is not None and result.usage.total_tokens == 15
