"""DB 模式鉴权测试：api_keys 表查表、停用拒绝、未命中 401、租户身份写 request.state。"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from fast_llm_gateway.api.deps import get_gateway, get_prompt_registry
from fast_llm_gateway.api.idempotency import IdempotencyStore
from fast_llm_gateway.main import app
from fast_llm_gateway.middleware.auth import ApiKeyVerifier, _hash_key
from fast_llm_gateway.prompts.manager import PromptRegistry
from fast_llm_gateway.storage.models import ApiKey

from fakes.adapter import ok_events

FIXTURE_PROMPTS = __import__("pathlib").Path(__file__).parent.parent / "fixtures" / "prompts"


async def _insert_key(session_factory, raw: str, *, name="t", rate_limit=60, is_active=True) -> int:  # type: ignore[no-untyped-def]
    """插入一把测试密钥（存哈希），返回主键 id。"""
    async with session_factory() as session:
        row = ApiKey(key_hash=_hash_key(raw), name=name, rate_limit=rate_limit, is_active=is_active)
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return row.id


@pytest.fixture
async def db_api(make_engine, make_entry, session_factory):
    """DB 模式 API 装配：SQLite 内存库 + DB 鉴权校验器 + 假 engine。"""
    def _build(entries):  # type: ignore[no-untyped-def]
        engine, repo, _ = make_engine(entries)
        app.dependency_overrides[get_gateway] = lambda: engine
        app.dependency_overrides[get_prompt_registry] = lambda: PromptRegistry.from_directory(FIXTURE_PROMPTS)
        app.state.idempotency = IdempotencyStore()
        app.state.db_session_factory = session_factory
        app.state.api_key_verifier = ApiKeyVerifier(session_factory)  # DB 模式
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        return SimpleNamespace(client=client, engine=engine, entries=entries)
    yield _build
    app.dependency_overrides.clear()
    app.state.api_key_verifier = ApiKeyVerifier()  # 还原 env 模式
    app.state.db_session_factory = None


def _entries(make_entry):  # type: ignore[no-untyped-def]
    """构造单端点正常脚本。"""
    return [make_entry("fake-a/model-x", [ok_events()])]


async def test_db_key_hit_200_and_tenant_wired(db_api, make_entry, session_factory):
    """验证 DB 命中放行：200 且租户身份（key:{id}）生效于许可控制。"""
    key_id = await _insert_key(session_factory, "gw-test-key")
    env = db_api(_entries(make_entry))
    async with env.client as client:
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "agent-fast", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": "Bearer gw-test-key"},
        )
    assert resp.status_code == 200
    assert f"key:{key_id}" in env.engine._admission._tenants  # type: ignore[attr-defined]


async def test_missing_key_401(db_api, make_entry, session_factory):
    """验证 DB 模式无 Authorization 头返回 401 invalid_api_key。"""
    await _insert_key(session_factory, "gw-test-key")
    env = db_api(_entries(make_entry))
    async with env.client as client:
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "agent-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_api_key"


async def test_unknown_key_401(db_api, make_entry, session_factory):
    """验证哈希未命中返回 401。"""
    await _insert_key(session_factory, "gw-real-key")
    env = db_api(_entries(make_entry))
    async with env.client as client:
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "agent-fast", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": "Bearer gw-wrong-key"},
        )
    assert resp.status_code == 401


async def test_inactive_key_401(db_api, make_entry, session_factory):
    """验证 is_active=False 的 Key 被拒绝（401）。"""
    await _insert_key(session_factory, "gw-disabled-key", is_active=False)
    env = db_api(_entries(make_entry))
    async with env.client as client:
        resp = await client.post(
            "/v1/chat/completions",
            json={"model": "agent-fast", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": "Bearer gw-disabled-key"},
        )
    assert resp.status_code == 401
