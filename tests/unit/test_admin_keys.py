"""admin 密钥发放接口测试：明文仅首次、列表不含哈希、停用生效、未配置引导 Key 时关闭。"""
from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from fast_llm_gateway.main import app
from fast_llm_gateway.middleware.auth import ApiKeyVerifier, _hash_key
from fast_llm_gateway.storage.models import ApiKey

_ADMIN_HEADERS = {"X-Admin-Key": "test-admin-secret"}


@pytest.fixture
async def admin_api(session_factory, monkeypatch):
    """admin 接口装配：SQLite 内存库 + GATEWAY_ADMIN_KEY 引导。"""
    monkeypatch.setenv("GATEWAY_ADMIN_KEY", "test-admin-secret")
    app.state.db_session_factory = session_factory
    app.state.api_key_verifier = ApiKeyVerifier()  # env 模式无 Key：放行
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    yield client, session_factory
    app.state.db_session_factory = None


async def test_create_returns_plaintext_once(admin_api):
    """验证创建密钥：明文仅本次响应返回，库中只存 sha256 哈希。"""
    client, sf = admin_api
    async with client:
        resp = await client.post("/admin/keys", json={"name": "ci", "rate_limit": 120},
                                 headers=_ADMIN_HEADERS)
    assert resp.status_code == 201
    body = resp.json()
    assert body["key"].startswith("gw-")           # 明文仅此一次
    assert body["name"] == "ci" and body["rate_limit"] == 120
    async with sf() as session:
        row = await session.scalar(select(ApiKey).where(ApiKey.id == body["id"]))
    assert row is not None
    assert row.key_hash == _hash_key(body["key"])  # 库中只有哈希
    assert body["key"] not in row.key_hash


async def test_list_excludes_hash(admin_api):
    """验证列表接口不含哈希与明文。"""
    client, _ = admin_api
    async with client:
        await client.post("/admin/keys", json={"name": "a"}, headers=_ADMIN_HEADERS)
        resp = await client.get("/admin/keys", headers=_ADMIN_HEADERS)
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert set(items[0]) == {"id", "name", "rate_limit", "is_active"}


async def test_deactivate_takes_effect(admin_api):
    """验证停用生效：is_active 置 False 且 DB 模式鉴权拒绝该 Key。"""
    client, sf = admin_api
    async with client:
        created = (await client.post("/admin/keys", json={"name": "x"},
                                     headers=_ADMIN_HEADERS)).json()
        resp = await client.post(f"/admin/keys/{created['id']}/deactivate", headers=_ADMIN_HEADERS)
    assert resp.status_code == 200
    assert resp.json()["is_active"] is False
    verifier = ApiKeyVerifier(sf)
    assert await verifier.lookup(created["key"]) is None  # 停用后查表拒绝


async def test_admin_disabled_404(admin_api, monkeypatch):
    """验证未配置 GATEWAY_ADMIN_KEY 时密钥接口关闭（404）。"""
    monkeypatch.delenv("GATEWAY_ADMIN_KEY", raising=False)
    client, _ = admin_api
    async with client:
        resp = await client.post("/admin/keys", json={"name": "x"}, headers=_ADMIN_HEADERS)
    assert resp.status_code == 404


async def test_wrong_admin_key_401(admin_api):
    """验证 X-Admin-Key 不匹配返回 401。"""
    client, _ = admin_api
    async with client:
        resp = await client.post("/admin/keys", json={"name": "x"},
                                 headers={"X-Admin-Key": "wrong"})
    assert resp.status_code == 401


async def test_admin_bypasses_bearer_in_db_mode(admin_api, session_factory):
    """验证管理面独立：DB 模式空表（无任何合法 Bearer Key）时，仅凭 X-Admin-Key 可创建首把 Key。"""
    client, _ = admin_api
    # DB 模式恒强制鉴权；空表 = 不存在任何可通过 Bearer 校验的 Key（引导场景）
    app.state.api_key_verifier = ApiKeyVerifier(session_factory)
    async with client:
        resp = await client.post("/admin/keys", json={"name": "bootstrap"},
                                 headers=_ADMIN_HEADERS)  # 注意：无 Authorization 头
    assert resp.status_code == 201
    assert resp.json()["key"].startswith("gw-")
