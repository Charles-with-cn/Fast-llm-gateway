"""L3 Protocol 显式分类测试：缺 choices / 未知事件 / 畸形 chunk 三处产出点。"""
from __future__ import annotations

import json

import httpx
import pytest

from fast_llm_gateway.core.config import EndpointCfg, ProviderCfg
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer, Stage
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter


def _sse(lines: list[str]) -> bytes:
    """把若干 data 载荷编码为 SSE 字节流。"""
    return "".join(f"data: {line}\n\n" for line in lines).encode("utf-8")


def _make_adapter(handler, *, streaming: bool = True) -> OpenAICompatibleAdapter:  # type: ignore[no-untyped-def]
    """用 MockTransport 构造 Adapter（零真实网络、零真实 Key）。"""
    caps = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], streaming=streaming)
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


def _req() -> ChatRequest:
    """构造最小 Chat 领域请求。"""
    return ChatRequest(
        request_id="req_l3",
        requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
    )


def _assert_l3_common(err: DomainError, raw: str) -> None:
    """L3 共性断言：不可重试、可 fallback、客户端 message 不含供应商原文。"""
    assert err.retryable is False
    assert err.fallbackable is True
    assert raw not in err.message


async def test_missing_choices_classified():
    """验证非流式响应缺 choices 分类为 MISSING_CHOICES（layer=PROTOCOL，原始摘要只进 detail）。"""
    raw = json.dumps({"unexpected": "payload"})
    adapter = _make_adapter(
        lambda req: httpx.Response(200, json={"unexpected": "payload"}), streaming=False
    )
    with pytest.raises(DomainError) as exc_info:
        async for _ in adapter.chat_stream(_req()):
            pass
    err = exc_info.value
    assert err.code is ErrorCode.MISSING_CHOICES
    assert err.layer is Layer.PROTOCOL
    assert err.stage is Stage.VALIDATE_OUTPUT
    assert err.detail is not None and "unexpected" in err.detail["summary"]
    _assert_l3_common(err, raw)


async def test_unknown_event_classified():
    """验证未知事件结构分类为 UNKNOWN_EVENT（layer=PROTOCOL，事件摘要只进 detail）。"""
    raw = '{"foo": "bar"}'
    adapter = _make_adapter(lambda req: httpx.Response(200, content=_sse([raw, "[DONE]"])))
    with pytest.raises(DomainError) as exc_info:
        async for _ in adapter.chat_stream(_req()):
            pass
    err = exc_info.value
    assert err.code is ErrorCode.UNKNOWN_EVENT
    assert err.layer is Layer.PROTOCOL
    assert err.stage is Stage.GENERATION
    assert err.detail is not None and "foo" in err.detail["summary"]
    _assert_l3_common(err, raw)


async def test_malformed_chunk_classified():
    """验证 SSE data 行 JSON 解析失败分类为 MALFORMED_CHUNK（layer=PROTOCOL，原始行只进 detail）。"""
    raw = "not-json{{{"
    adapter = _make_adapter(lambda req: httpx.Response(200, content=_sse([raw, "[DONE]"])))
    with pytest.raises(DomainError) as exc_info:
        async for _ in adapter.chat_stream(_req()):
            pass
    err = exc_info.value
    assert err.code is ErrorCode.MALFORMED_CHUNK
    assert err.layer is Layer.PROTOCOL
    assert err.stage is Stage.GENERATION
    assert err.detail is not None and raw in err.detail["line"]
    _assert_l3_common(err, raw)
