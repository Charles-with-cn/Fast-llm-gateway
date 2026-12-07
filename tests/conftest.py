"""测试共享夹具：配置加载、EndpointEntry/Engine 工厂、最小请求、假时钟。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fast_llm_gateway.audit.logger import AuditLogger
from fast_llm_gateway.core.config import EndpointCfg, PriceEntry, ProviderCfg, load_config
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role
from fast_llm_gateway.gateway.engine import GatewayEngine
from fast_llm_gateway.gateway.health import HealthTracker
from fast_llm_gateway.gateway.router import Router
from fast_llm_gateway.middleware.rate_limit import AdmissionControl
from fast_llm_gateway.providers.registry import EndpointEntry, EndpointRegistry
from fast_llm_gateway.validation.manager import RulesetRegistry
from fast_llm_gateway.validation.semantic import SemanticValidator

from fakes.adapter import FakeAdapter
from fakes.repo import InMemoryTraceRepo

FIXTURES = Path(__file__).parent / "fixtures"
# 业务规则集 fixtures：项目根 config/validation（pytest 从项目根运行）
VALIDATION_FIXTURES = Path(__file__).parent.parent / "config" / "validation"


@pytest.fixture
def test_cfg():
    """加载测试配置（config.test.yaml），返回 (GatewayConfig, policy_version)。"""
    return load_config(FIXTURES / "config.test.yaml")


@pytest.fixture
def make_entry():
    """EndpointEntry 工厂：按脚本组装 FakeAdapter 端点（默认 chat_completions 能力）。"""
    def _make(
        endpoint_id: str,
        script: list,
        *,
        capabilities: Capabilities | None = None,
        priority: int = 10,
        prices: list[PriceEntry] | None = None,
    ) -> EndpointEntry:
        provider_name, model = endpoint_id.split("/", 1)
        provider = ProviderCfg(
            name=provider_name,
            base_url="http://fake",
            api_key_env="FAKE_KEY",
            endpoints=[EndpointCfg(model=model)],  # 配置模型要求至少一个端点声明
        )
        caps = capabilities or Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS])
        price_list = prices or []
        blended = (price_list[-1].input_per_1m + price_list[-1].output_per_1m) / 2 if price_list else 0.0
        return EndpointEntry(
            id=endpoint_id,
            provider=provider,
            model=model,
            capabilities=caps,
            priority=priority,
            blended_cost=blended,
            adapter=FakeAdapter(endpoint_id, caps, script),
            prices=price_list,
        )
    return _make


@pytest.fixture
def make_engine(test_cfg):
    """GatewayEngine 组装工厂：内存 repo + FakeAdapter 注册表，返回 (engine, repo, health)。"""
    cfg, policy_version = test_cfg

    def _make(entries: list[EndpointEntry], *, validator=None, semantic=None):  # type: ignore[no-untyped-def]
        registry = EndpointRegistry({e.id: e for e in entries})
        health = HealthTracker(cfg.health)
        repo = InMemoryTraceRepo()
        router = Router(registry, health, cfg.aliases, policy_version, recorder=repo)
        audit = AuditLogger(cfg.audit, repo)
        admission = AdmissionControl(cfg.limits)
        if semantic is None:
            # 默认装配 L4 语义校验器：规则集来自 config/validation fixtures
            semantic = SemanticValidator(RulesetRegistry.from_directory(VALIDATION_FIXTURES))
        engine = GatewayEngine(
            cfg, registry, router, health, audit, admission, validator=validator, semantic=semantic
        )
        return engine, repo, health
    return _make


@pytest.fixture
def chat_req():
    """最小合法 ChatRequest（别名 agent-fast，单条 user 消息）。"""
    return ChatRequest(
        request_id="req_test",
        requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
    )


@pytest.fixture(autouse=True)
def _fake_provider_keys(monkeypatch):
    """真实 Adapter 测试默认注入假 Provider Key：空 Key 前置报错（AUTH_FAILED）后构造/调用需要非空环境变量。"""
    for name in ("NONEXISTENT_KEY", "FAKE_KEY", "FAKE_SECRET"):
        monkeypatch.setenv(name, "sk-test")


@pytest.fixture(autouse=True)
def _route_config_override(test_cfg):
    """路由别名预检统一注入测试配置：与 make_engine 引擎别名同源，避免 API 测试读真实 config.yaml。"""
    from fast_llm_gateway.api.deps import get_config
    from fast_llm_gateway.main import app

    cfg, _ = test_cfg
    app.dependency_overrides[get_config] = lambda: cfg
    yield
    app.dependency_overrides.pop(get_config, None)


@pytest.fixture
async def session_factory():
    """SQLite 内存异步会话工厂：离线验证 PG 仓库/鉴权/密钥发放行为（表结构按 models.py 全量建）。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool

    from fast_llm_gateway.storage.models import Base

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,                 # 单连接池：内存库跨会话可见
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def no_real_wait(monkeypatch):
    """消除真实等待：asyncio.sleep 只记录并推进假时钟，time.monotonic 替换为可控假时钟。"""
    clock = {"now": 1000.0}
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        """假 sleep：记录时长并推进假时钟，不真正等待。"""
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
    return SimpleNamespace(
        sleeps=sleeps,
        advance=lambda s: clock.__setitem__("now", clock["now"] + s),
    )
