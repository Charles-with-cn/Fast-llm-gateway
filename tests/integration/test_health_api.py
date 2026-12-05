"""/health/providers 集成测试：快照结构与探测元数据（无探测数据时 null）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from fast_llm_gateway.api.deps import get_gateway, get_prompt_registry
from fast_llm_gateway.api.idempotency import IdempotencyStore
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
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
        app.state.idempotency = IdempotencyStore()
        app.state.api_key_verifier = ApiKeyVerifier()       # 未配置 Key：开发模式放行
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        return SimpleNamespace(client=client, engine=engine, repo=repo, entries=entries)
    yield _build
    app.dependency_overrides.clear()


async def test_providers_snapshot_structure(api, make_entry):
    """验证快照结构：一次成功调用后端点上报 status/score/p50_ttft，探测元数据为 null。"""
    env = api([make_entry("fake-a/model-x", [ok_events()])])
    async with env.client as client:
        await client.post("/v1/chat/completions", json={
            "model": "agent-fast", "messages": [{"role": "user", "content": "hi"}],
        })
        resp = await client.get("/health/providers")
    assert resp.status_code == 200
    items = {item["endpoint"]: item for item in resp.json()}
    assert "fake-a/model-x" in items
    item = items["fake-a/model-x"]
    assert item["status"] == "healthy"
    assert item["score"] == 1.0
    assert "p50_ttft_ms" in item
    assert item["last_probe_at"] is None     # 无探测数据时元数据为 null
    assert item["last_probe_ok"] is None


async def test_providers_snapshot_reflects_circuit(api, make_entry):
    """验证熔断状态反映到快照：连续失败后端点 status=circuit_open。"""
    failing = DomainError(ErrorCode.TIMEOUT, "timeout", layer=Layer.TRANSPORT)
    entries = [
        make_entry("fake-a/model-x", [failing]),
        make_entry("fake-b/model-y", [failing]),
    ]
    env = api(entries)
    async with env.client as client:
        for _ in range(3):  # 两端点各失败多次，驱动双熔断
            await client.post("/v1/chat/completions", json={
                "model": "agent-fast", "messages": [{"role": "user", "content": "hi"}],
            })
        resp = await client.get("/health/providers")
    items = {item["endpoint"]: item for item in resp.json()}
    assert items["fake-a/model-x"]["status"] == "circuit_open"
    assert items["fake-b/model-y"]["status"] == "circuit_open"
    assert items["fake-a/model-x"]["score"] == 0.0
