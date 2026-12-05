"""结构化输出测试：本地校验、fence 提取与自治修复链路（流式/非流式）。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities, JsonSchemaSupport
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.domain.events import ContentDelta, Done, MessageStart, Notice
from fast_llm_gateway.domain.messages import (
    ChatRequest,
    Message,
    ResponseFormat as DomainResponseFormat,
    Role,
)
from fast_llm_gateway.gateway.engine import JsonSchemaValidator, _extract_json
from fast_llm_gateway.providers.base import collect

from fakes.adapter import FakeAdapter, ok_events

_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


# 结构化测试端点需声明原生 JSON Schema 能力，否则被路由能力过滤拒绝
_STRUCTURED_CAPS = Capabilities(
    api_shapes=[ApiShape.CHAT_COMPLETIONS],
    json_schema=JsonSchemaSupport.NATIVE,
)


def _fmt() -> DomainResponseFormat:
    """构造 json_schema 结构化输出要求。"""
    return DomainResponseFormat(
        type="json_schema",
        json_schema={"name": "answer", "schema": _SCHEMA, "strict": True},
    )


def _structured_req(**kwargs) -> ChatRequest:  # type: ignore[no-untyped-def]
    """构造结构化 Chat 领域请求（别名 agent-structured）。"""
    return ChatRequest(
        request_id="req_struct",
        requested_model="agent-structured",
        messages=[Message(role=Role.USER, content="hi")],
        response_format=_fmt(),
        **kwargs,
    )


def _json_events(text: str) -> list:
    """构造输出指定文本的正常事件序列。"""
    return ok_events(text=text)


def test_valid_json_passes():
    """验证合法 JSON 且 Schema 合法时校验通过。"""
    validator = JsonSchemaValidator()
    assert validator.validate('{"answer": "ok"}', _fmt()) is None


def test_fenced_json_extracted():
    """验证 Markdown fence 包裹的 JSON 提取后通过。"""
    fenced = '```json\n{"answer": "ok"}\n```'
    assert _extract_json(fenced) == '{"answer": "ok"}'
    assert JsonSchemaValidator().validate(fenced, _fmt()) is None
    assert _extract_json("plain") == "plain"  # 非 fence 原样返回


async def test_invalid_json_triggers_repair(make_engine, make_entry):
    """验证语法错误进入修复链路（Adapter 被再次调用且最终通过）。"""
    entries = [make_entry("fake-a/model-x", capabilities=_STRUCTURED_CAPS, script=[
        _json_events("not json at all"),
        _json_events('{"answer": "fixed"}'),
    ])]
    engine, _repo, _health = make_engine(entries)
    # 非流式：行内修复不触发，由 chat() 的 _repair_loop 干净重试
    result = await engine.chat(_structured_req())
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 2
    assert result.message.content == '{"answer": "fixed"}'


def test_type_error_triggers_repair():
    """验证类型错误被本地校验检出（返回错误摘要）。"""
    error = JsonSchemaValidator().validate('{"answer": 123}', _fmt())
    assert error is not None
    assert "123" in error or "string" in error


def test_missing_field_triggers_repair():
    """验证缺必填字段被本地校验检出。"""
    error = JsonSchemaValidator().validate("{}", _fmt())
    assert error is not None
    assert "answer" in error


def test_extra_field_respects_schema():
    """验证额外字段按 additionalProperties 语义判定。"""
    validator = JsonSchemaValidator()
    # 声明 additionalProperties: false → 额外字段失败
    assert validator.validate('{"answer": "ok", "extra": 1}', _fmt()) is not None
    # 未声明 → 额外字段放行
    loose = DomainResponseFormat(
        type="json_schema",
        json_schema={"name": "s", "schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
        }},
    )
    assert validator.validate('{"answer": "ok", "extra": 1}', loose) is None


async def test_repair_once_succeeds(make_engine, make_entry):
    """验证修复一次成功，新 call_id 带 -repair-1 后缀。"""
    entries = [make_entry("fake-a/model-x", capabilities=_STRUCTURED_CAPS, script=[
        _json_events("not json"),
        _json_events('{"answer": "fixed"}'),
    ])]
    engine, _repo, _health = make_engine(entries)
    result = await engine.chat(_structured_req())
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 2
    assert adapter.calls[1].request_id == "req_struct-repair-1"
    assert result.message.content == '{"answer": "fixed"}'


async def test_repair_exhausted_fails(make_engine, make_entry):
    """验证达修复上限抛 schema_violation，不退回未校验内容。"""
    entries = [make_entry("fake-a/model-x", capabilities=_STRUCTURED_CAPS, script=[_json_events("still not json")])]
    engine, _repo, _health = make_engine(entries)
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(_structured_req())
    assert exc_info.value.code is ErrorCode.SCHEMA_VIOLATION
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 3  # 原始 + 2 次修复，达上限即停


async def test_stream_notice_then_repair(make_engine, make_entry):
    """验证流式场景先发 Notice 事件再修复。"""
    entries = [make_entry("fake-a/model-x", capabilities=_STRUCTURED_CAPS, script=[
        _json_events("not json"),
        _json_events('{"answer": "repaired"}'),
    ])]
    engine, _repo, _health = make_engine(entries)
    req = _structured_req(stream=True)
    events = [e async for e in engine.chat_stream(req)]
    types = [type(e) for e in events]
    assert Notice in types
    notice_index = types.index(Notice)
    # Notice 之后出现修复后的完整文本增量
    deltas_after = [e for e in events[notice_index + 1:] if isinstance(e, ContentDelta)]
    assert deltas_after and deltas_after[-1].text == '{"answer": "repaired"}'
    assert events[types.index(Notice)].reason == "schema_repair"
