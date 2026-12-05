"""storage 装配双模式测试：有/无 DATABASE_URL 时 repo 选择、租户身份接线。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.api import deps
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role
from fast_llm_gateway.storage.repositories.audit_repo import PgAuditRepo

from fakes.adapter import ok_events


@pytest.fixture(autouse=True)
def _clear_dep_caches():
    """每个用例前后清空 lru_cache，避免环境变量污染跨用例泄漏。"""
    deps.get_session_factory.cache_clear()
    deps.get_gateway.cache_clear()
    yield
    deps.get_session_factory.cache_clear()
    deps.get_gateway.cache_clear()


def test_no_database_url_memory_mode(monkeypatch):
    """验证未配置 DATABASE_URL 时会话工厂为 None 且审计 repo 降级为空。"""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert deps.get_session_factory() is None
    gateway = deps.get_gateway()
    assert gateway._audit._repo is None  # type: ignore[attr-defined]


def test_database_url_pg_mode(monkeypatch):
    """验证配置 DATABASE_URL 后装配 PgAuditRepo（三写路径生效，不发起真实连接）。"""
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/gateway")
    factory = deps.get_session_factory()
    assert factory is not None
    gateway = deps.get_gateway()
    assert isinstance(gateway._audit._repo, PgAuditRepo)  # type: ignore[attr-defined]


async def test_tenant_identity_wired_to_admission(make_engine, make_entry):
    """验证租户身份从路由层传入许可控制：tenant_key 生效于租户桶。"""
    entries = [make_entry("fake-a/model-x", [ok_events()])]
    engine, repo, _ = make_engine(entries)
    req = ChatRequest(
        request_id="req_tenant",
        requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
    )
    await engine.chat(req, tenant_key="key:7", tenant_rpm=5)
    assert "key:7" in engine._admission._tenants  # type: ignore[attr-defined]
