"""Responses API 集成测试：流式序列、非流式 JSON、能力缺口、不支持字段、幂等。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from fast_llm_gateway.api.deps import get_gateway, get_prompt_registry
from fast_llm_gateway.api.idempotency import IdempotencyStore
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.main import app
from fast_llm_gateway.middleware.auth import ApiKeyVerifier
from fast_llm_gateway.prompts.manager import PromptRegistry

from fakes.adapter import ok_events

FIXTURE_PROMPTS = Path(__file__).parent.parent / "fixtures" / "prompts"
_RESPONSES_CAPS = Capabilities(api_shapes=[ApiShape.RESPONSES])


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


def _responses_entries(make_entry, text="hello"):  # type: ignore[no-untyped-def]
    """构造具备原生 Responses 能力的单端点（输出指定文本）。"""
    return [
        make_entry("fake-a/model-x", [ok_events(text=text)], capabilities=_RESPONSES_CAPS),
        make_entry("fake-b/model-y", [ok_events(text=text, resolved_model="fake-b/model-y")],
                   capabilities=_RESPONSES_CAPS),
    ]


async def test_responses_stream_sse(api, make_entry):
    """验证流式 SSE 端到端帧序列：created → delta → completed。"""
    env = api(_responses_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi", "stream": True,
        })
    assert resp.status_code == 200
    body = resp.text
    assert "response.created" in body
    assert "response.output_text.delta" in body
    assert "response.completed" in body
    assert "hello" in body


async def test_responses_non_stream_json(api, make_entry):
    """验证非流式返回完整 response JSON 对象（output 数组 + usage 细目）。"""
    env = api(_responses_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi",
        })
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert body["model"] == "fake-a/model-x"
    assert body["output"][0]["content"][0]["text"] == "hello"
    assert body["usage"]["total_tokens"] == 15
    assert body["usage"]["input_tokens_details"]["cached_tokens"] == 0


async def test_capability_gap_bridged(api, make_entry):
    """验证别名链仅 chat 端点时 Responses 请求经桥接成功（api_shape 不再硬拒，契约更新：原 400 unsupported_capability）。"""
    entries = [  # 仅 chat_completions 能力
        make_entry("fake-a/model-x", [ok_events()]),
        make_entry("fake-b/model-y", [ok_events(resolved_model="fake-b/model-y")]),
    ]
    env = api(entries)
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi",
        })
    assert resp.status_code == 200
    assert resp.json()["status"] == "completed"
    from fast_llm_gateway.domain.messages import ChatRequest
    assert isinstance(env.entries[0].adapter.calls[0], ChatRequest)  # 桥接证据：上游收到翻译后的 ChatRequest


async def test_text_format_json_object_accepted(api, make_entry):
    """231 验证 text.format json_object 放行：不再被 L1 拒绝，正常 200 出参。"""
    from fast_llm_gateway.domain.capabilities import JsonSchemaSupport

    caps = Capabilities(api_shapes=[ApiShape.RESPONSES], json_schema=JsonSchemaSupport.JSON_OBJECT)
    entries = [make_entry("fake-a/model-x", [ok_events(text="{}")], capabilities=caps)]
    env = api(entries)
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi",
            "text": {"format": {"type": "json_object"}},
        })
    assert resp.status_code == 200
    assert resp.json()["status"] == "completed"


async def test_text_format_json_schema_requires_name_and_schema(api, make_entry):
    """232 验证 json_schema 档缺 name/schema → 400（L1 语法校验）。"""
    env = api(_responses_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi",
            "text": {"format": {"type": "json_schema"}},
        })
    assert resp.status_code == 400


async def test_text_format_capability_gate(api, make_entry):
    """235 验证能力门：端点 json_schema=none + json_object → 400；json_schema 档非 NATIVE → 400。"""
    from fast_llm_gateway.domain.capabilities import JsonSchemaSupport

    caps_none = Capabilities(api_shapes=[ApiShape.RESPONSES], json_schema=JsonSchemaSupport.NONE)
    entries_none = [
        make_entry("fake-a/model-x", [ok_events()], capabilities=caps_none),
        make_entry("fake-b/model-y", [ok_events(resolved_model="fake-b/model-y")], capabilities=caps_none),
    ]
    env = api(entries_none)
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi",
            "text": {"format": {"type": "json_object"}},
        })
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "unsupported_capability"

    caps_obj = Capabilities(api_shapes=[ApiShape.RESPONSES], json_schema=JsonSchemaSupport.JSON_OBJECT)
    entries_obj = [
        make_entry("fake-a/model-x", [ok_events()], capabilities=caps_obj),
        make_entry("fake-b/model-y", [ok_events(resolved_model="fake-b/model-y")], capabilities=caps_obj),
    ]
    env2 = api(entries_obj)
    async with env2.client as client:
        resp2 = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi",
            "text": {"format": {"type": "json_schema", "name": "s", "schema": {"type": "object"}}},
        })
    assert resp2.status_code == 400
    assert resp2.json()["error"]["code"] == "unsupported_capability"


async def test_unsupported_params_listed(api, make_entry):
    """验证不支持字段全量列出：store/background 一次列全。"""
    env = api(_responses_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi", "store": True, "background": True,
        })
    assert resp.status_code == 400
    body = resp.json()["error"]
    assert body["code"] == "unsupported_parameter"
    assert set(body["unsupported_params"]) == {"store", "background"}


async def test_idempotent_replay(api, make_entry):
    """验证幂等重放：同键同指纹返回同一响应且不重复调用上游。"""
    env = api(_responses_entries(make_entry))
    payload = {"model": "agent-fast", "input": "hi"}
    async with env.client as client:
        r1 = await client.post("/v1/responses", json=payload, headers={"Idempotency-Key": "k1"})
        r2 = await client.post("/v1/responses", json=payload, headers={"Idempotency-Key": "k1"})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json() == r2.json()
    assert len(env.entries[0].adapter.calls) == 1


async def test_idempotent_conflict_409(api, make_entry):
    """验证同键异指纹返回 409 idempotency_conflict。"""
    env = api(_responses_entries(make_entry))
    async with env.client as client:
        await client.post("/v1/responses", json={"model": "agent-fast", "input": "hi"},
                          headers={"Idempotency-Key": "k2"})
        resp = await client.post("/v1/responses", json={"model": "agent-fast", "input": "bye"},
                                 headers={"Idempotency-Key": "k2"})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "idempotency_conflict"


async def test_stream_with_idempotency_key_400(api, make_entry):
    """验证流式请求带 Idempotency-Key 返回 400 idempotency_stream_unsupported。"""
    env = api(_responses_entries(make_entry))
    async with env.client as client:
        resp = await client.post("/v1/responses", json={
            "model": "agent-fast", "input": "hi", "stream": True,
        }, headers={"Idempotency-Key": "k3"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "idempotency_stream_unsupported"
