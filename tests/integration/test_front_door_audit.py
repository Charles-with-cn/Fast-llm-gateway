"""前置拒绝统一审计测试：路由层拒绝（别名/能力/429）与 normalizer 层拒绝（模板/L2）留痕，L1/401 豁免。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select
from starlette.requests import Request

from fast_llm_gateway.api.deps import get_gateway, get_prompt_registry
from fast_llm_gateway.api.errors import domain_error_handler
from fast_llm_gateway.api.idempotency import IdempotencyStore
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role, ToolDefinition
from fast_llm_gateway.main import app
from fast_llm_gateway.middleware.auth import ApiKeyVerifier
from fast_llm_gateway.prompts.manager import PromptRegistry
from fast_llm_gateway.storage.models import CallRecord

from fakes.adapter import FakeAdapter, ok_events

FIXTURE_PROMPTS = Path(__file__).parent.parent / "fixtures" / "prompts"


async def _all_traces(session_factory) -> list:  # type: ignore[no-untyped-def]
    """读取内存库全部 call_records 行。"""
    async with session_factory() as session:
        return list((await session.scalars(select(CallRecord))).all())


@pytest.fixture
async def front_api(make_engine, make_entry, session_factory, monkeypatch):
    """API 装配：假引擎 + 内存库会话工厂接管前置拒绝留痕落库（get_session_factory 打桩）。"""
    monkeypatch.setattr(
        "fast_llm_gateway.api.deps.get_session_factory", lambda: session_factory
    )

    def _build(entries=None):  # type: ignore[no-untyped-def]
        """构建测试环境（默认双 chat 端点）。"""
        if entries is None:
            entries = [
                make_entry("fake-a/model-x", [ok_events()]),
                make_entry("fake-b/model-y", [ok_events(resolved_model="fake-b/model-y")]),
            ]
        engine, repo, health = make_engine(entries)
        app.dependency_overrides[get_gateway] = lambda: engine
        app.dependency_overrides[get_prompt_registry] = lambda: PromptRegistry.from_directory(FIXTURE_PROMPTS)
        app.state.idempotency = IdempotencyStore()
        app.state.api_key_verifier = ApiKeyVerifier()  # 未配置 Key：开发模式放行
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        return SimpleNamespace(client=client, engine=engine, repo=repo, entries=entries)
    yield _build
    app.dependency_overrides.clear()


async def test_unknown_alias_rejected_audited(make_engine, chat_req, no_real_wait):
    """239 验证未知别名：UNKNOWN_MODEL_ALIAS + traces 恰 1 条 REJECTED（无端点）+ route_decisions 无新增。"""
    engine, repo, _ = make_engine([])
    chat_req.requested_model = "ghost-alias"
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(chat_req)
    assert exc_info.value.code is ErrorCode.UNKNOWN_MODEL_ALIAS
    assert len(repo.records) == 1
    rec = repo.records[0]
    assert rec.terminal_state == "rejected"
    assert rec.requested_model == "ghost-alias"
    assert rec.error_code == ErrorCode.UNKNOWN_MODEL_ALIAS.value
    assert rec.provider == "" and rec.resolved_model == ""   # 无端点
    assert rec.error_http_status == 400
    assert repo.decisions == []                              # 决策未构造，零新增


async def test_capability_exhausted_rejected_audited(make_engine, make_entry, chat_req):
    """240 验证能力全拒：UNSUPPORTED_CAPABILITY + 1 条 REJECTED + route_decisions 恰 1 条（候选全 rejected）。"""
    caps_no_tools = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], tools=False)
    entries = [
        make_entry("fake-a/model-x", [ok_events()], capabilities=caps_no_tools),
        make_entry("fake-b/model-y", [ok_events()], capabilities=caps_no_tools),
    ]
    engine, repo, _ = make_engine(entries)
    chat_req.tools = [ToolDefinition(name="t", parameters={})]
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(chat_req)
    assert exc_info.value.code is ErrorCode.UNSUPPORTED_CAPABILITY
    assert len(repo.records) == 1
    assert repo.records[0].terminal_state == "rejected"
    assert repo.records[0].error_code == ErrorCode.UNSUPPORTED_CAPABILITY.value
    assert len(repo.decisions) == 1                          # 决策记录保留（可解释性不丢）
    decision = repo.decisions[0]
    assert len(decision.rejected) == 2
    assert all(r.step == "capability" for r in decision.rejected)


async def test_prompt_not_found_rejection_audited(front_api, session_factory):
    """241 验证模板未注册：400 prompt_not_found + 恰 1 条 REJECTED trace。"""
    env = front_api()
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "prompt": {"name": "ghost", "version": "v1", "variables": {}},
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "prompt_not_found"
    traces = await _all_traces(session_factory)
    assert len(traces) == 1
    assert traces[0].terminal_state == "rejected"
    assert traces[0].error_code == "prompt_not_found"
    assert traces[0].requested_model == "agent-fast"
    assert traces[0].provider == "" and traces[0].resolved_model == ""


async def test_prompt_variable_invalid_rejection_audited(front_api, session_factory):
    """242 验证模板变量缺失：400 prompt_variable_invalid + 恰 1 条 REJECTED trace。"""
    env = front_api()
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "prompt": {"name": "basic", "version": "v1", "variables": {}},  # 缺必填 user_input
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "prompt_variable_invalid"
    traces = await _all_traces(session_factory)
    assert len(traces) == 1
    assert traces[0].terminal_state == "rejected"
    assert traces[0].error_code == "prompt_variable_invalid"


async def test_prompt_context_exceeded_rejection_audited(session_factory, monkeypatch):
    """243 验证上下文超预算：handler 级构造 PROMPT_CONTEXT_EXCEEDED → 恰 1 条 REJECTED trace。"""
    monkeypatch.setattr(
        "fast_llm_gateway.api.deps.get_session_factory", lambda: session_factory
    )
    payload = json.dumps({"model": "agent-fast", "messages": []}).encode()

    async def receive():  # type: ignore[no-untyped-def]
        """一次性吐出请求体的 ASGI receive。"""
        return {"type": "http.request", "body": payload, "more_body": False}

    request = Request(
        {"type": "http", "method": "POST", "path": "/v1/chat/completions", "headers": []},
        receive,
    )
    request.state.request_id = "req_ctx"
    err = DomainError(
        ErrorCode.PROMPT_CONTEXT_EXCEEDED, "Prompt exceeds context budget.", layer=Layer.REQUEST
    )
    resp = await domain_error_handler(request, err)
    assert resp.status_code == 400
    traces = await _all_traces(session_factory)
    assert len(traces) == 1
    assert traces[0].terminal_state == "rejected"
    assert traces[0].error_code == "prompt_context_exceeded"


async def test_prompt_conflict_rejection_audited(front_api, session_factory):
    """244 验证 prompt 与 messages 同传：400 prompt_conflict + 恰 1 条 REJECTED trace。"""
    env = front_api()
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "prompt": {"name": "basic", "version": "v1", "variables": {"user_input": "x"}},
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "prompt_conflict"
    traces = await _all_traces(session_factory)
    assert len(traces) == 1
    assert traces[0].terminal_state == "rejected"
    assert traces[0].error_code == "prompt_conflict"


async def test_unsupported_params_rejection_audited(front_api, session_factory):
    """245 验证 L2 词汇拒绝：不支持字段 → 400 unsupported_parameter + 恰 1 条 REJECTED trace。"""
    env = front_api()
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "logprobs": True,
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "unsupported_parameter"
    traces = await _all_traces(session_factory)
    assert len(traces) == 1
    assert traces[0].terminal_state == "rejected"
    assert traces[0].error_code == "unsupported_parameter"


async def test_l1_and_401_exempt_from_audit(front_api, session_factory, monkeypatch):
    """246 验证豁免钉死：L1 语法错误（400 invalid_request）与 401 鉴权失败均无审计新增。"""
    env = front_api()
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": "not-a-list",                    # L1 语法：类型非法
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_request"
    assert await _all_traces(session_factory) == []      # L1 零留痕

    # 401：env 模式配置 Key 后无 Bearer → 中间件短路 401，不进异常处理器
    monkeypatch.setenv("GATEWAY_API_KEYS", "sk-real-key")
    app.state.api_key_verifier = ApiKeyVerifier()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client2:
        resp = await client2.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
        })
    assert resp.status_code == 401
    assert await _all_traces(session_factory) == []      # 401 零留痕


async def test_audit_failure_isolated(front_api, session_factory, monkeypatch):
    """247 验证留痕故障隔离：留痕抛错时错误响应仍正常返回（400 prompt_not_found）。"""
    env = front_api()

    async def broken_insert(self, record):  # type: ignore[no-untyped-def]
        """留痕故障注入：直接抛错。"""
        raise RuntimeError("db down")

    monkeypatch.setattr(
        "fast_llm_gateway.storage.repositories.audit_repo.PgAuditRepo.insert", broken_insert
    )
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "prompt": {"name": "ghost", "version": "v1", "variables": {}},
        })
    assert resp.status_code == 400                       # 错误响应不受留痕故障影响
    assert resp.json()["error"]["code"] == "prompt_not_found"
