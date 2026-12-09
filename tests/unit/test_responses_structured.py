"""Responses 结构化输出全链测试：领域映射、载荷构造、write-once 校验、修复接通、翻译互映。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.api.normalizers import responses as norm
from fast_llm_gateway.core.config import EndpointCfg, ProviderCfg
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities, JsonSchemaSupport
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.domain.messages import (
    ChatRequest,
    Message,
    ResponseFormat,
    ResponsesRequest,
    Role,
)
from fast_llm_gateway.gateway.translate import chat_to_responses, responses_to_chat
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter
from fast_llm_gateway.schemas.responses import ResponsesApiRequest

from fakes.adapter import FakeAdapter, ok_events

import httpx

_STRUCTURED_RESPONSES_CAPS = Capabilities(
    api_shapes=[ApiShape.RESPONSES],
    json_schema=JsonSchemaSupport.NATIVE,
)

_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
}


def _responses_structured_req(**kwargs) -> ResponsesRequest:  # type: ignore[no-untyped-def]
    """构造带 text_format 的 Responses 领域请求（默认 json_object 档，可覆盖）。"""
    kwargs.setdefault("text_format", ResponseFormat(type="json_object"))
    return ResponsesRequest(
        request_id="req_rstruct",
        requested_model="agent-structured",
        input=[Message(role=Role.USER, content="hi")],
        **kwargs,
    )


def test_text_format_domain_mapping():
    """233 验证领域映射：扁平 text.format → 领域嵌套 ResponseFormat（name/schema/strict 入 json_schema dict）。"""
    api_req = ResponsesApiRequest(
        model="agent-fast",
        input="hi",
        text={"format": {
            "type": "json_schema",
            "name": "answer",
            "schema": _SCHEMA,
            "description": "答案对象",
            "strict": True,
        }},
    )
    domain = norm.to_domain(api_req, "req_map")
    fmt = domain.text_format
    assert fmt is not None and fmt.type == "json_schema"
    assert fmt.json_schema is not None
    assert fmt.json_schema["name"] == "answer"
    assert fmt.json_schema["schema"] == _SCHEMA
    assert fmt.json_schema["strict"] is True
    assert fmt.json_schema["description"] == "答案对象"
    # text 档不产出结构化要求
    plain = norm.to_domain(ResponsesApiRequest(model="agent-fast", input="hi"), "req_plain")
    assert plain.text_format is None


def test_adapter_payload_text_format_flat():
    """234 验证 adapter 载荷：payload["text"]["format"] 扁平结构，name 缺省 output、strict 透传。"""
    provider = ProviderCfg(
        name="fake-a", base_url="http://fake", api_key_env="NONEXISTENT_KEY",
        endpoints=[EndpointCfg(model="model-x")],
    )
    adapter = OpenAICompatibleAdapter(
        name="fake-a/model-x", capabilities=_STRUCTURED_RESPONSES_CAPS, provider=provider,
        model="model-x", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
    )
    req = _responses_structured_req(text_format=ResponseFormat(
        type="json_schema",
        json_schema={"name": None, "schema": _SCHEMA, "strict": True},
    ))
    payload = adapter._to_responses_payload(req, stream=False)
    fmt = payload["text"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["name"] == "output"            # 缺省 output
    assert fmt["schema"] == _SCHEMA
    assert fmt["strict"] is True              # strict 透传
    assert "description" not in fmt           # 未提供时不出现
    # json_object 档：仅 type
    payload2 = adapter._to_responses_payload(_responses_structured_req(), stream=False)
    assert payload2["text"]["format"] == {"type": "json_object"}


async def test_responses_write_once_failed_trace(make_engine, make_entry):
    """236 验证 write-once：responses 非流式非法 JSON → trace FAILED + output_validation=failed。"""
    entries = [make_entry("fake-a/model-x", [ok_events(text="not json")], capabilities=_STRUCTURED_RESPONSES_CAPS)]
    engine, repo, _ = make_engine(entries)
    req = ResponsesRequest(
        request_id="req_w1", requested_model="agent-fast",   # agent-fast 修复默认关闭
        input=[Message(role=Role.USER, content="hi")],
        text_format=ResponseFormat(type="json_object"),
    )
    with pytest.raises(DomainError) as exc_info:
        await engine.responses(req)
    assert exc_info.value.code is ErrorCode.SCHEMA_VIOLATION
    rec = repo.records[0]
    assert rec.terminal_state == "failed"
    assert rec.output_validation == "failed"
    assert rec.error_code == ErrorCode.SCHEMA_VIOLATION.value


async def test_responses_repair_connected(make_engine, make_entry):
    """237 验证修复接通：responses 非流式校验失败 + repair 开 → 修复成功交付（修复请求经桥接回上游）。"""
    entries = [make_entry("fake-a/model-x", capabilities=_STRUCTURED_RESPONSES_CAPS, script=[
        ok_events(text="not json"),
        ok_events(text='{"answer": "fixed"}'),
    ])]
    engine, repo, _ = make_engine(entries)
    result = await engine.responses(_responses_structured_req(
        text_format=ResponseFormat(type="json_schema", json_schema={"name": "answer", "schema": _SCHEMA}),
    ))
    assert result.message.content == '{"answer": "fixed"}'
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 2
    assert isinstance(adapter.calls[1], ResponsesRequest)  # chat 形态修复请求经桥接回 responses 上游
    assert adapter.calls[1].request_id == "req_rstruct-repair-1"
    states = [(r.terminal_state, r.output_validation) for r in repo.records]
    assert ("failed", "failed") in states and ("completed", "passed") in states


def test_translate_format_roundtrip():
    """238 验证翻译互映：response_format ↔ text_format 双向桥接往返一致。"""
    fmt = ResponseFormat(type="json_schema", json_schema={"name": "answer", "schema": _SCHEMA, "strict": True})
    chat_req = ChatRequest(
        request_id="req_rt", requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
        response_format=fmt,
    )
    responses_req = chat_to_responses(chat_req)
    assert responses_req.text_format is fmt or responses_req.text_format == fmt
    back = responses_to_chat(responses_req)
    assert back.response_format == fmt
    assert back.request_id == chat_req.request_id
    # 无格式时双向均为 None
    plain = chat_to_responses(ChatRequest(
        request_id="req_p", requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
    ))
    assert plain.text_format is None
    assert responses_to_chat(plain).response_format is None
