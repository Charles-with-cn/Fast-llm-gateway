"""model 守卫回归：空 model 拦截、未知别名正常异常（修复流式 200 已发后 ASGI 裸崩）、路由失败落 Trace、to_sse DomainError 兜底。"""
from __future__ import annotations

import httpx
import pytest

from fast_llm_gateway.api.deps import get_gateway
from fast_llm_gateway.api.normalizers.chat_completions import to_sse
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role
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


async def test_route_resolve_failure_writes_trace(make_engine, make_entry):
    """验证路由失败落痕：fake TraceRepo 收到 terminal_state=failed 且错误码正确的最小 Trace。"""
    engine, repo, _ = make_engine([make_entry("fake/m1", script=[])])
    req = ChatRequest(
        request_id="req_guard",
        requested_model="ghost-alias",
        messages=[Message(role=Role.USER, content="hi")],
    )
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(req)
    assert exc_info.value.code is ErrorCode.UNKNOWN_MODEL_ALIAS
    assert len(repo.records) == 1
    trace = repo.records[0]
    assert trace.terminal_state == "failed"
    assert trace.error_code == "unknown_model_alias"


async def test_to_sse_catches_domain_error():
    """验证 to_sse 兜底：事件流首 chunk 前抛 DomainError → 输出 error 帧并以 [DONE] 终止。"""

    async def failing():  # type: ignore[no-untyped-def]
        """立即抛 DomainError 的事件流（模拟重试耗尽等终态）。"""
        raise DomainError(ErrorCode.TIMEOUT, "boom", layer=Layer.TRANSPORT)
        yield  # pragma: no cover - 形式上的 async generator

    frames = [frame async for frame in to_sse(failing())]
    assert any(frame.startswith("event: error") for frame in frames)
    assert frames[-1] == "data: [DONE]\n\n"
