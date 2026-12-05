"""L4 业务规则集成测试：别名绑定规则集端到端——audit_only 放行、truncate 422、流式终止。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from fast_llm_gateway.api.deps import get_gateway, get_prompt_registry
from fast_llm_gateway.api.idempotency import IdempotencyStore
from fast_llm_gateway.main import app
from fast_llm_gateway.middleware.auth import ApiKeyVerifier
from fast_llm_gateway.prompts.manager import PromptRegistry

from fakes.adapter import ok_events

FIXTURE_PROMPTS = Path(__file__).parent.parent / "fixtures" / "prompts"


@pytest.fixture
def api(make_engine, make_entry):
    """API 装配工厂：dependency_overrides 注入假 engine，返回命名空间（client/engine/repo/entries）。"""
    def _build(entries):  # type: ignore[no-untyped-def]
        engine, repo, health = make_engine(entries)
        app.dependency_overrides[get_gateway] = lambda: engine
        app.dependency_overrides[get_prompt_registry] = lambda: PromptRegistry.from_directory(FIXTURE_PROMPTS)
        app.state.idempotency = IdempotencyStore()          # 每个用例独立幂等存储
        app.state.api_key_verifier = ApiKeyVerifier()       # 未配置 Key：开发模式放行
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        return SimpleNamespace(client=client, engine=engine, repo=repo, entries=entries)
    yield _build
    app.dependency_overrides.clear()


def _moderated_entries(make_entry, text):  # type: ignore[no-untyped-def]
    """构造 alias agent-moderated 需要的单端点（输出指定文本）。"""
    return [make_entry("fake-a/model-x", [ok_events(text=text)])]


async def test_audit_only_passes_with_violation_logged(api, make_entry):
    """验证 audit_only 违规放行：200 返回且审计含违规摘要与规则集引用。"""
    env = api(_moderated_entries(make_entry, "APPROVED"))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-moderated",
            "messages": [{"role": "user", "content": "review"}],
        })
    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "APPROVED"
    trace = env.repo.records[0]
    assert trace.semantic_ruleset is not None and trace.semantic_ruleset.startswith("ticket_rules@v1#")
    assert trace.semantic_violations is not None
    assert "verdict_with_score" in trace.semantic_violations  # 理想输出应带分数，缺失仅记审计


async def test_truncate_returns_422(api, make_entry):
    """验证 truncate 违规非流式返回 422 且错误码为 business_rule_violation。"""
    env = api(_moderated_entries(make_entry, "MAYBE"))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-moderated",
            "messages": [{"role": "user", "content": "review"}],
        })
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "business_rule_violation"
    assert "MAYBE" not in resp.text  # 违规明细不进客户端响应体


async def test_stream_truncate_emits_error_event(api, make_entry):
    """验证流式 truncate 违规发 ErrorEvent 终止（不重试、不拼接）。"""
    env = api(_moderated_entries(make_entry, "MAYBE"))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-moderated",
            "messages": [{"role": "user", "content": "review"}],
            "stream": True,
        })
    assert resp.status_code == 200  # 流式以 200 开始，错误经事件传递
    assert "business_rule_violation" in resp.text
    assert env.entries[0].adapter.calls.__len__() == 1  # 不重试
