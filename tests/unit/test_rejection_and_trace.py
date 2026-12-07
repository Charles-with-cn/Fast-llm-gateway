"""评价项④测试：429 拒绝审计留痕、失败 trace 兜底打点、非流式 write-once、UPSTREAM_4XX 错误码。"""
from __future__ import annotations

import json

import pytest

from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities, JsonSchemaSupport
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.messages import (
    ChatRequest,
    Message,
    ResponseFormat as DomainResponseFormat,
    Role,
)
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter

from fakes.adapter import FakeAdapter, ok_events

# 结构化端点需声明原生 JSON Schema 能力，否则被路由能力过滤拒绝
_STRUCTURED_CAPS = Capabilities(
    api_shapes=[ApiShape.CHAT_COMPLETIONS],
    json_schema=JsonSchemaSupport.NATIVE,
)


def _structured_req(**kwargs) -> ChatRequest:  # type: ignore[no-untyped-def]
    """构造 json_object 结构化请求（别名 agent-structured，repair 开启）。"""
    return ChatRequest(
        request_id="req_ws",
        requested_model="agent-structured",
        messages=[Message(role=Role.USER, content="hi")],
        response_format=DomainResponseFormat(type="json_object"),
        **kwargs,
    )


def _429() -> DomainError:
    """构造上游 429 领域错误。"""
    return DomainError(ErrorCode.RATE_LIMITED, "Provider rate limited.", layer=Layer.PROVIDER)


async def test_rejected_429_writes_trace(make_engine, make_entry, chat_req, no_real_wait):
    """214 验证许可拒绝（RPM 超限 → 对外 429）：REJECTED 边界 trace（无端点、终态、错误码、usage NULL）。"""
    entries = [make_entry("fake-a/model-x", [ok_events(text="ok")])]
    engine, repo, _ = make_engine(entries)
    await engine.chat(chat_req, tenant_key="t-1", tenant_rpm=1)  # 首请求占满 RPM=1
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(chat_req, tenant_key="t-1", tenant_rpm=1)
    assert exc_info.value.code is ErrorCode.CONCURRENCY_LIMIT
    rejected = [r for r in repo.records if r.terminal_state == "rejected"]
    assert len(rejected) == 1
    rec = rejected[0]
    assert rec.provider == "" and rec.resolved_model == ""  # 拒绝发生在任何上游调用之前
    assert rec.error_code == ErrorCode.CONCURRENCY_LIMIT.value
    assert rec.error_http_status == 429
    assert rec.usage is None
    assert len(repo.records) == 2  # 首请求 completed + 拒绝 rejected，无其他记录


async def test_fallback_success_rejected_then_final(make_engine, make_entry, chat_req, no_real_wait):
    """215 验证主 429 备成功：主端点 failed（rate_limited、usage NULL）+ 备端点 completed，两条端点 trace。"""
    entries = [make_entry("fake-a/model-x", [_429()]), make_entry("fake-b/model-y", [ok_events(text="ok")])]
    engine, repo, _ = make_engine(entries)
    result = await engine.chat(chat_req)
    assert result.message.content == "ok"
    assert len(repo.records) == 2
    failed, completed = repo.records[0], repo.records[1]
    assert failed.terminal_state == "failed"
    assert failed.error_code == ErrorCode.RATE_LIMITED.value
    assert failed.usage is None  # 失败跳无用量
    assert completed.terminal_state == "completed"
    assert not any(r.terminal_state == "rejected" for r in repo.records)  # 端点级失败非许可拒绝


async def test_transport_error_no_fallback_no_rejected(make_engine, make_entry, chat_req, no_real_wait):
    """216 验证单端点传输错：仅最终 failed trace（非 rejected），无 detail 残留。"""
    entries = [make_entry("fake-a/model-x", [DomainError(ErrorCode.TIMEOUT, "t", layer=Layer.TRANSPORT)])]
    engine, repo, _ = make_engine(entries)
    with pytest.raises(DomainError):
        await engine.chat(chat_req)
    assert len(repo.records) == 1
    rec = repo.records[0]
    assert rec.terminal_state == "failed"
    assert rec.error_detail is None
    assert rec.error_code == ErrorCode.TIMEOUT.value


async def test_failed_trace_total_ms_positive(make_engine, make_entry, chat_req, no_real_wait):
    """217 验证失败路径 trace：兜底打点保证 total_ms > 0，done = 终结时刻。"""
    entries = [
        make_entry("fake-a/model-x", [DomainError(ErrorCode.TIMEOUT, "t", layer=Layer.TRANSPORT)]),
        make_entry("fake-b/model-y", [DomainError(ErrorCode.TIMEOUT, "t", layer=Layer.TRANSPORT)]),
    ]
    engine, repo, _ = make_engine(entries)
    with pytest.raises(DomainError):
        await engine.chat(chat_req)
    rec = repo.records[-1]
    assert rec.latency_breakdown["total_ms"] > 0
    assert rec.terminal_state == "failed"


async def test_nonstream_write_once_failed_then_repair(make_engine, make_entry):
    """218 验证非流式 write-once：首轮 failed + 修复轮 passed，修复成功交付。"""
    entries = [make_entry("fake-a/model-x", capabilities=_STRUCTURED_CAPS, script=[
        ok_events(text="not json"),
        ok_events(text='{"ok": true}'),
    ])]
    engine, repo, _ = make_engine(entries)
    result = await engine.chat(_structured_req())
    assert json.loads(result.message.content) == {"ok": True}
    states = [(r.terminal_state, r.output_validation) for r in repo.records]
    assert ("failed", "failed") in states
    assert ("completed", "passed") in states


async def test_nonstream_repair_exhausted_write_once(make_engine, make_entry):
    """219 验证非流式修复耗尽：原始 + 各修复轮均落 failed trace，全部轮次可见。"""
    entries = [make_entry("fake-a/model-x", capabilities=_STRUCTURED_CAPS, script=[ok_events(text="not json")])]
    engine, repo, _ = make_engine(entries)
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(_structured_req())
    assert exc_info.value.code is ErrorCode.SCHEMA_VIOLATION
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 3  # 原始 + 2 次修复（max_attempts=2）
    failed = [r for r in repo.records if r.terminal_state == "failed" and r.output_validation == "failed"]
    assert len(failed) == 3  # write-once：每轮失败均留痕，零重复成功记录


def test_upstream_4xx_code_and_http_map():
    """220 验证 UPSTREAM_4XX 契约：分类映射存在、HTTP 400/invalid_request_error、不重试不 fallback。"""
    from fast_llm_gateway.domain.errors import ERROR_HTTP_MAP, FALLBACKABLE, RETRYABLE

    assert ERROR_HTTP_MAP[ErrorCode.UPSTREAM_4XX] == (400, "invalid_request_error")
    assert ErrorCode.UPSTREAM_4XX not in RETRYABLE
    assert ErrorCode.UPSTREAM_4XX not in FALLBACKABLE
    adapter = OpenAICompatibleAdapter.__new__(OpenAICompatibleAdapter)  # 仅调纯函数式分类方法，无需初始化
    import httpx

    err = adapter._classify_http_error(422, '{"error": "bad param"}', httpx.Headers())
    assert err.code is ErrorCode.UPSTREAM_4XX
    assert err.message == "Upstream rejected the request as invalid."
    assert err.detail["status"] == 422 and "bad param" in err.detail["body"]
