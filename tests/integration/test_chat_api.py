"""Chat API 集成测试：ASGITransport 驱动全链路，假 engine 注入，零真实网络。"""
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


def _both_entries(make_entry, script_a=None):  # type: ignore[no-untyped-def]
    """构造 alias agent-fast 需要的双端点。"""
    return [
        make_entry("fake-a/model-x", script_a or [ok_events(text="hello")]),
        make_entry("fake-b/model-y", [ok_events(resolved_model="fake-b/model-y")]),
    ]


async def test_chat_non_stream_200(api, make_entry):
    """验证非流式请求完整 200 链路。"""
    env = api(_both_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
        })
    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["message"]["content"] == "hello"
    assert body["model"] == "fake-a/model-x"
    assert body["usage"]["total_tokens"] == 15


async def test_chat_stream_sse(api, make_entry):
    """验证流式 SSE 逐 chunk 输出且以 [DONE] 结束。"""
    env = api(_both_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        })
    assert resp.status_code == 200
    assert "chat.completion.chunk" in resp.text
    assert "hello" in resp.text
    assert resp.text.rstrip().endswith("data: [DONE]")


async def test_unsupported_params_listed(api, make_entry):
    """验证不支持字段全量列出于 unsupported_params。"""
    env = api(_both_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "logprobs": True,
        })
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "unsupported_parameter"
    assert "logprobs" in error["unsupported_params"]


async def test_capability_gap_400(api, make_entry):
    """验证能力缺口返回 400 unsupported_capability。"""
    env = api(_both_entries(make_entry))  # 默认能力 tools=False
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "tools": [{"type": "function", "function": {"name": "f", "parameters": {}}}],
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "unsupported_capability"


async def test_prompt_messages_conflict_400(api, make_entry):
    """验证 prompt 与 messages 同传返回 400。"""
    env = api(_both_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast",
            "messages": [{"role": "user", "content": "hi"}],
            "prompt": {"name": "basic", "version": "v1", "variables": {"user_input": "x"}},
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "prompt_conflict"


async def test_idempotent_replay(api, make_entry):
    """验证同键同指纹重放且 Adapter 调用次数不增加。"""
    env = api(_both_entries(make_entry))
    payload = {"model": "agent-fast", "messages": [{"role": "user", "content": "hi"}]}
    async with env.client as client:
        resp1 = await client.post("/v1/chat/completions", json=payload, headers={"Idempotency-Key": "k1"})
        resp2 = await client.post("/v1/chat/completions", json=payload, headers={"Idempotency-Key": "k1"})
    assert resp1.status_code == 200
    assert resp2.status_code == 200
    assert resp2.json() == resp1.json()  # 重放同一响应
    adapter = env.entries[0].adapter
    assert len(adapter.calls) == 1  # 真实调用不增加


async def test_idempotent_conflict_409(api, make_entry):
    """验证同键异指纹返回 409。"""
    env = api(_both_entries(make_entry))
    async with env.client as client:
        resp1 = await client.post("/v1/chat/completions", json={
            "model": "agent-fast", "messages": [{"role": "user", "content": "hi"}],
        }, headers={"Idempotency-Key": "k1"})
        resp2 = await client.post("/v1/chat/completions", json={
            "model": "agent-fast", "messages": [{"role": "user", "content": "changed"}],
        }, headers={"Idempotency-Key": "k1"})
    assert resp1.status_code == 200
    assert resp2.status_code == 409
    assert resp2.json()["error"]["code"] == "idempotency_conflict"


async def test_rate_limit_429(api, make_entry, test_cfg):
    """验证限流触发返回 429 且带 Retry-After。"""
    test_cfg[0].limits.global_concurrency = 0  # 全局并发槽清零，触发拒绝
    env = api(_both_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast", "messages": [{"role": "user", "content": "hi"}],
        })
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "concurrency_limit"
    assert resp.headers["Retry-After"] == "1.0"


async def test_auth_401(api, make_entry, monkeypatch):
    """验证无 Key 且配置鉴权时返回 401。"""
    monkeypatch.setenv("GATEWAY_API_KEYS", "valid-key")
    env = api(_both_entries(make_entry))
    app.state.api_key_verifier = ApiKeyVerifier()  # 已配置 Key：进入强制鉴权
    async with env.client as client:
        resp = await client.post("/v1/chat/completions", json={
            "model": "agent-fast", "messages": [{"role": "user", "content": "hi"}],
        })
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_api_key"


async def test_models_list(api, make_entry):
    """验证 GET /v1/models 返回别名列表。"""
    env = api(_both_entries(make_entry))
    async with env.client as client:
        resp = await client.get("/v1/models")
    assert resp.status_code == 200
    assert resp.json()["object"] == "list"
    assert isinstance(resp.json()["data"], list)
