"""model 守卫回归：空 model 拦截、未知别名正常异常（修复流式 200 已发后 ASGI 裸崩）、to_sse DomainError 兜底、detail 信息分级留痕。"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import httpx
import pytest

from fast_llm_gateway.api.deps import get_gateway
from fast_llm_gateway.api.errors import domain_error_handler
from fast_llm_gateway.api.normalizers.chat_completions import to_sse
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.main import app
from fast_llm_gateway.middleware.auth import ApiKeyVerifier


class _FakeGateway:
    """假 Gateway：守卫生效时绝不到达网关层，触达即失败。"""

    async def chat(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("不应到达网关")

    async def chat_stream(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("不应到达网关")
        yield


@pytest.fixture
async def api_client():
    """装配 ASGI 测试客户端：env 免鉴权 + 假 Gateway（别名预检在到达网关前拒绝）。"""
    app.state.api_key_verifier = ApiKeyVerifier()  # env 模式无 Key：放行
    app.dependency_overrides[get_gateway] = lambda: _FakeGateway()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    async with client:
        yield client
    app.dependency_overrides.clear()


async def test_empty_model_rejected_l1(api_client):
    """验证空 model 在 L1 拒绝：400 invalid_request 且 params 含 model。"""
    resp = await api_client.post(
        "/v1/chat/completions",
        json={"model": "", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert "model" in error["params"]


async def test_unknown_alias_stream_normal_error(api_client):
    """验证未知别名 + stream=true：返回正常 JSON 错误体（非 200/ASGI 崩溃），错误码与 Router 一致。"""
    resp = await api_client.post(
        "/v1/chat/completions",
        json={"model": "ghost-alias", "messages": [{"role": "user", "content": "hi"}], "stream": True},
    )
    assert resp.status_code != 200
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json()["error"]["code"] == "unknown_model_alias"


async def test_to_sse_catches_domain_error():
    """验证 to_sse 兜底：事件流首 chunk 前抛 DomainError → 输出 error 帧并以 [DONE] 终止。"""

    async def failing():  # type: ignore[no-untyped-def]
        """立即抛 DomainError 的事件流（模拟重试耗尽等终态）。"""
        raise DomainError(ErrorCode.TIMEOUT, "boom", layer=Layer.TRANSPORT)
        yield  # pragma: no cover - 形式上的 async generator

    frames = [frame async for frame in to_sse(failing())]
    assert any(frame.startswith("event: error") for frame in frames)
    assert frames[-1] == "data: [DONE]\n\n"


async def test_domain_error_handler_logs_detail(caplog):
    """验证请求级拒绝日志带 detail：detail 非空时根因（如 last_error）进入 warning 记录（仅日志，不外发客户端）。"""
    err = DomainError(
        ErrorCode.ALL_PROVIDERS_EXHAUSTED,
        "All providers exhausted.",
        layer=Layer.PROVIDER,
        detail={"last_error": "provider API key env 'KIMI_API_KEY' is not set or empty."},
    )
    request = SimpleNamespace(state=SimpleNamespace(request_id="req_detail"))
    with caplog.at_level(logging.WARNING, logger="fast_llm_gateway.api.errors"):
        response = await domain_error_handler(request, err)  # type: ignore[arg-type]
    record = next(r for r in caplog.records if "request rejected" in r.getMessage())
    text = record.getMessage()
    assert "detail=" in text
    assert "KIMI_API_KEY" in text
    assert "KIMI_API_KEY" not in str(response.body)  # detail 仍不外发客户端


async def test_attempt_record_carries_error_message(make_engine, make_entry, chat_req, no_real_wait):
    """验证失败跳 AttemptRecord 携带根因 error_message，且超长消息截断 500 字符。"""
    long_message = "upstream exploded: " + "x" * 600
    error = DomainError(ErrorCode.PROVIDER_5XX, long_message, layer=Layer.PROVIDER)
    engine, repo, _ = make_engine([make_entry("fake-a/model-x", [error])])
    req = chat_req.model_copy(update={"requested_model": "agent-structured"})  # 无 fallback 链，单端点重试后耗尽
    with pytest.raises(DomainError):
        await engine.chat(req)
    assert repo.attempts, "失败跳应有 attempt 记录"
    attempt = repo.attempts[0]
    assert attempt.error_message is not None
    assert attempt.error_message.startswith("upstream exploded: ")
    assert len(attempt.error_message) == 500  # 超长截断


async def test_attempt_error_detail_json_truncated(make_engine, make_entry, chat_req, no_real_wait):
    """验证失败跳 error_detail 为 err.detail 的 JSON（含上游原始 body），超长截断 1000 字符。"""
    detail = {"status": 502, "body": "raw " + "y" * 2000}
    error = DomainError(ErrorCode.PROVIDER_5XX, "Provider temporarily unavailable.", layer=Layer.PROVIDER, detail=detail)
    engine, repo, _ = make_engine([make_entry("fake-a/model-x", [error])])
    req = chat_req.model_copy(update={"requested_model": "agent-structured"})  # 无 fallback 链
    with pytest.raises(DomainError):
        await engine.chat(req)
    attempt = repo.attempts[0]
    assert attempt.error_detail is not None
    assert attempt.error_detail.startswith('{"status": 502')
    assert len(attempt.error_detail) == 1000  # 超长截断


async def test_trace_error_detail_with_code(make_engine, make_entry, chat_req, no_real_wait):
    """验证失败端点 Trace 的 error_detail 与 error_code 同存（detail 仅审计侧，不外发）。"""
    detail = {"status": 502, "body": "upstream raw body"}
    error = DomainError(ErrorCode.PROVIDER_5XX, "Provider temporarily unavailable.", layer=Layer.PROVIDER, detail=detail)
    engine, repo, _ = make_engine([make_entry("fake-a/model-x", [error])])
    req = chat_req.model_copy(update={"requested_model": "agent-structured"})
    with pytest.raises(DomainError):
        await engine.chat(req)
    trace = repo.records[0]
    assert trace.error_code == "provider_5xx"
    assert trace.error_detail is not None and "upstream raw body" in trace.error_detail


async def test_attempt_failure_warning_logs_detail(make_engine, make_entry, chat_req, no_real_wait, caplog):
    """验证每跳失败 warning 含 code/provider/detail 根因（仅受控日志，不外发客户端）。"""
    error = DomainError(
        ErrorCode.PROVIDER_5XX, "Provider temporarily unavailable.",
        layer=Layer.PROVIDER, detail={"status": 502, "body": "vendor internal trace"},
    )
    engine, repo, _ = make_engine([make_entry("fake-a/model-x", [error])])
    req = chat_req.model_copy(update={"requested_model": "agent-structured"})
    with caplog.at_level(logging.WARNING, logger="fast_llm_gateway.gateway.engine"):
        with pytest.raises(DomainError):
            await engine.chat(req)
    record = next(r for r in caplog.records if "attempt failed" in r.getMessage())
    text = record.getMessage()
    assert "provider_5xx" in text and "fake-a" in text and "vendor internal trace" in text


async def test_exhausted_error_carries_last_detail(make_engine, make_entry, chat_req, no_real_wait):
    """验证链耗尽错误的 detail.last_error.detail == 最后一跳的原始 detail。"""
    err_a = DomainError(ErrorCode.TIMEOUT, "a timeout", layer=Layer.TRANSPORT, detail={"endpoint": "a"})
    err_b = DomainError(ErrorCode.PROVIDER_5XX, "b 5xx", layer=Layer.PROVIDER, detail={"endpoint": "b"})
    engine, repo, _ = make_engine([
        make_entry("fake-a/model-x", [err_a]),
        make_entry("fake-b/model-y", [err_b]),
    ])
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(chat_req)
    assert exc_info.value.code is ErrorCode.ALL_PROVIDERS_EXHAUSTED
    assert exc_info.value.detail["last_error"]["detail"] == {"endpoint": "b"}
