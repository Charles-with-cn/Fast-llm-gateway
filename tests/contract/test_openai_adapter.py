"""OpenAI-compatible Adapter 契约测试：httpx.MockTransport 驱动，零真实网络。"""
from __future__ import annotations

import json

import httpx
import pytest

from fast_llm_gateway.core.config import EndpointCfg, ProviderCfg
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities, TokenParam
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.events import ContentDelta, Done, MessageStart, ToolCallDelta, UsageEvent
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter


def _sse(lines: list[str]) -> bytes:
    """把若干 data 载荷编码为 SSE 字节流。"""
    return "".join(f"data: {line}\n\n" for line in lines).encode("utf-8")


def _make_adapter(handler, *, capabilities: Capabilities | None = None) -> OpenAICompatibleAdapter:  # type: ignore[no-untyped-def]
    """用 MockTransport 构造 Adapter（零真实网络、零真实 Key）。"""
    caps = capabilities or Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS])
    provider = ProviderCfg(
        name="fake-a", base_url="http://fake", api_key_env="NONEXISTENT_KEY",
        endpoints=[EndpointCfg(model="model-x")],
    )
    return OpenAICompatibleAdapter(
        name="fake-a/model-x",
        capabilities=caps,
        provider=provider,
        model="model-x",
        transport=httpx.MockTransport(handler),
    )


def _req(**kwargs) -> ChatRequest:  # type: ignore[no-untyped-def]
    """构造最小 Chat 领域请求。"""
    return ChatRequest(
        request_id="req_contract",
        requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
        **kwargs,
    )


async def _collect(adapter: OpenAICompatibleAdapter, req: ChatRequest) -> list:  # type: ignore[no-untyped-def]
    """消费 Adapter 事件流为列表。"""
    return [event async for event in adapter.chat_stream(req)]


async def test_text_delta_normalization():
    """验证普通文本 SSE delta 归一化为 ContentDelta 且顺序一致。"""
    payload = _sse([
        json.dumps({"choices": [{"delta": {"content": "你"}, "finish_reason": None}]}),
        json.dumps({"choices": [{"delta": {"content": "好"}, "finish_reason": None}]}),
        json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        "[DONE]",
    ])
    adapter = _make_adapter(lambda req: httpx.Response(200, content=payload))
    events = await _collect(adapter, _req())
    deltas = [e.text for e in events if isinstance(e, ContentDelta)]
    assert deltas == ["你", "好"]
    assert isinstance(events[-1], Done) and events[-1].finish_reason == "stop"


async def test_finish_reason_mapping():
    """验证 finish_reason 归一化映射：function_call→tool_calls、未知值→stop。"""
    responses = iter([
        httpx.Response(200, content=_sse([
            json.dumps({"choices": [{"delta": {}, "finish_reason": "function_call"}]}), "[DONE]",
        ])),
        httpx.Response(200, content=_sse([
            json.dumps({"choices": [{"delta": {}, "finish_reason": "some_unknown"}]}), "[DONE]",
        ])),
    ])
    adapter = _make_adapter(lambda req: next(responses))
    done1 = [e for e in await _collect(adapter, _req()) if isinstance(e, Done)][0]
    done2 = [e for e in await _collect(adapter, _req()) if isinstance(e, Done)][0]
    assert done1.finish_reason == "tool_calls"
    assert done2.finish_reason == "stop"


async def test_usage_present():
    """验证末包 usage 提取，含 cached/reasoning 细目。"""
    payload = _sse([
        json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}),
        json.dumps({
            "choices": [],
            "usage": {
                "prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150,
                "prompt_tokens_details": {"cached_tokens": 20},
                "completion_tokens_details": {"reasoning_tokens": 10},
            },
        }),
        "[DONE]",
    ])
    adapter = _make_adapter(lambda req: httpx.Response(200, content=payload))
    events = await _collect(adapter, _req())
    usage_events = [e for e in events if isinstance(e, UsageEvent)]
    assert len(usage_events) == 1
    usage = usage_events[0].usage
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (100, 50, 150)
    assert usage.cached_tokens == 20
    assert usage.reasoning_tokens == 10


async def test_usage_absent():
    """验证无 usage 时不产出 UsageEvent。"""
    payload = _sse([
        json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}),
        "[DONE]",
    ])
    adapter = _make_adapter(lambda req: httpx.Response(200, content=payload))
    events = await _collect(adapter, _req())
    assert not any(isinstance(e, UsageEvent) for e in events)


async def test_rate_limit_429():
    """验证 429 映射 RATE_LIMITED 且 retry_after=2.0，message 不含供应商原文。"""
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"message": "vendor internal detail: quota xyz"}},
            headers={"Retry-After": "2"},
        )
    adapter = _make_adapter(handler)
    with pytest.raises(DomainError) as exc_info:
        await _collect(adapter, _req())
    err = exc_info.value
    assert err.code is ErrorCode.RATE_LIMITED
    assert err.retry_after == 2.0
    assert err.layer is Layer.PROVIDER
    assert err.message == "Provider rate limited."
    assert "quota xyz" not in err.message
    assert err.detail["status"] == 429  # 原始信息只进 detail


async def test_auth_401():
    """验证 401 映射 AUTH_FAILED，message 为固定最小文案。"""
    adapter = _make_adapter(lambda req: httpx.Response(401, json={"error": {"message": "bad key internal"}}))
    with pytest.raises(DomainError) as exc_info:
        await _collect(adapter, _req())
    err = exc_info.value
    assert err.code is ErrorCode.AUTH_FAILED
    assert err.message == "Provider authentication failed."
    assert "bad key internal" not in err.message


async def test_provider_5xx():
    """验证 500 映射 PROVIDER_5XX。"""
    adapter = _make_adapter(lambda req: httpx.Response(500, text="boom"))
    with pytest.raises(DomainError) as exc_info:
        await _collect(adapter, _req())
    assert exc_info.value.code is ErrorCode.PROVIDER_5XX


async def test_timeout_mapped():
    """验证 httpx.ReadTimeout 映射 TIMEOUT（L1 传输层）。"""
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out", request=req)
    adapter = _make_adapter(handler)
    with pytest.raises(DomainError) as exc_info:
        await _collect(adapter, _req())
    err = exc_info.value
    assert err.code is ErrorCode.TIMEOUT
    assert err.layer is Layer.TRANSPORT


async def test_non_stream_synthesis():
    """验证 streaming=false 端点合成 MessageStart+ContentDelta+Usage+Done 事件序列。"""
    body = {
        "id": "chatcmpl-1",
        "choices": [{"message": {"role": "assistant", "content": "你好"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
    }
    captured: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content))
        return httpx.Response(200, json=body)

    caps = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], streaming=False)
    adapter = _make_adapter(handler, capabilities=caps)
    events = await _collect(adapter, _req())
    assert captured[0]["stream"] is False  # 上游请求为非流式
    assert "stream_options" not in captured[0]
    types = [type(e) for e in events]
    assert types == [MessageStart, ContentDelta, UsageEvent, Done]
    assert events[1].text == "你好"


async def test_provider_request_id():
    """验证响应头 x-request-id 进入 MessageStart.provider_request_id。"""
    payload = _sse([
        json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}),
        "[DONE]",
    ])
    adapter = _make_adapter(
        lambda req: httpx.Response(200, content=payload, headers={"x-request-id": "vendor-req-123"})
    )
    events = await _collect(adapter, _req())
    starts = [e for e in events if isinstance(e, MessageStart)]
    assert starts[0].provider_request_id == "vendor-req-123"


async def test_token_param_mapping():
    """验证 max_output_tokens 按 capabilities.token_param 命名写入请求体。"""
    captured: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content))
        return httpx.Response(200, content=_sse([
            json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}), "[DONE]",
        ]))

    caps = Capabilities(
        api_shapes=[ApiShape.CHAT_COMPLETIONS],
        token_param=TokenParam.MAX_COMPLETION_TOKENS,
    )
    adapter = _make_adapter(handler, capabilities=caps)
    await _collect(adapter, _req(max_output_tokens=100))
    assert captured[0]["max_completion_tokens"] == 100
    assert "max_tokens" not in captured[0]
    assert "max_output_tokens" not in captured[0]


async def test_utf8_across_chunks():
    """验证多字节字符横跨两个 chunk 的字节流不产生乱码。"""
    payload = _sse([
        json.dumps({"choices": [{"delta": {"content": "你好世界"}, "finish_reason": None}]}, ensure_ascii=False),
        json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        "[DONE]",
    ])
    # 在首个多字节字符的中间切分字节流
    split_at = payload.index("你".encode("utf-8")) + 1
    chunks = [payload[:split_at], payload[split_at:]]

    async def stream():  # type: ignore[no-untyped-def]
        for chunk in chunks:
            yield chunk

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=stream())

    adapter = _make_adapter(handler)
    events = await _collect(adapter, _req())
    text = "".join(e.text for e in events if isinstance(e, ContentDelta))
    assert text == "你好世界"
