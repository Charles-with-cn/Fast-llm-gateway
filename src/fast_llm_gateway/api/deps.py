"""依赖注入：鉴权、配置、Provider 注册表与 Gateway 门面的装配点。"""
from __future__ import annotations

from functools import lru_cache
from typing import AsyncIterator, Protocol

from ..domain.events import StreamEvent
from ..domain.messages import AssistantResult, ChatRequest, ResponsesRequest


class Gateway(Protocol):
    """Gateway 门面协议：Router + 重试 + fallback + 四层校验管线。"""

    async def chat(
        self,
        req: ChatRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AssistantResult:
        """Chat 形态非流式调用。"""
        ...

    def chat_stream(
        self,
        req: ChatRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Chat 形态流式调用。"""
        ...

    def responses_stream(
        self,
        req: ResponsesRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Responses 形态流式调用。"""
        ...

    async def responses(
        self,
        req: ResponsesRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AssistantResult:
        """Responses 形态非流式调用。"""
        ...

    def health_snapshot(self) -> list[dict]:
        """全端点健康快照（/health/providers）。"""
        ...


@lru_cache
def get_config():
    """加载网关配置（GatewayConfig）：供 /v1/models 等只读路由使用。

    配置路径取环境变量 GATEWAY_CONFIG，默认 config/config.yaml；lru_cache 进程内缓存，
    重启生效。返回 load_config 元组首元素（不含 policy_version）。
    """
    import os

    from ..core.config import load_config

    cfg, _ = load_config(os.environ.get("GATEWAY_CONFIG", "config/config.yaml"))
    return cfg


@lru_cache
def get_session_factory():
    """共享数据库会话工厂：DATABASE_URL 已配置返回工厂，否则返回 None。

    配置只走环境变量（不加 config.yaml 字段）；连接池随进程共享，
    shutdown 时由 lifespan 调 engine.dispose() 释放。
    """
    import os

    url = os.environ.get("DATABASE_URL")
    if not url:
        return None
    from ..storage.db import create_session_factory

    return create_session_factory(url)


@lru_cache
def get_gateway() -> Gateway:
    """装配 Gateway 门面：加载配置 → 注册表 → 健康追踪 → 路由 → 引擎。

    配置路径取环境变量 GATEWAY_CONFIG，默认 config/config.yaml；重启生效。
    """
    import hashlib
    import json
    import os

    from ..audit.logger import AuditLogger
    from ..core.config import load_config
    from ..gateway.engine import GatewayEngine
    from ..gateway.health import HealthTracker
    from ..gateway.router import Router
    from ..middleware.rate_limit import AdmissionControl
    from ..providers.registry import EndpointRegistry
    from ..validation.manager import RulesetRegistry
    from ..validation.semantic import SemanticValidator

    cfg, policy_version = load_config(os.environ.get("GATEWAY_CONFIG", "config/config.yaml"))
    registry = EndpointRegistry.from_config(cfg)
    health = HealthTracker(cfg.health)
    # 审计双模式：DATABASE_URL 已配置 → PgAuditRepo（Trace/尝试/决策三写落库）；否则降级为 None
    session_factory = get_session_factory()
    repo = None
    if session_factory is not None:
        from ..storage.repositories.audit_repo import PgAuditRepo

        repo = PgAuditRepo(session_factory)
    audit = AuditLogger(cfg.audit, repo)
    admission = AdmissionControl(cfg.limits)
    # L4 业务规则引擎：启动加载规则集并做引用完整性校验（别名每条引用必须命中，否则拒绝启动）
    rulesets = RulesetRegistry.from_directory(cfg.validation_path)
    for alias_name, alias in cfg.aliases.items():
        for ref in alias.semantic_rules:
            try:
                rulesets.get(ref.name, ref.version)
            except Exception as exc:
                raise ValueError(
                    f"别名 '{alias_name}' 引用的规则集 '{ref.name}@{ref.version}' 未注册"
                ) from exc
    # 决策版本冻结：policy_version = sha256(配置规范化 + 全部规则集 hash)
    canonical = json.dumps(
        {"config": policy_version, "rulesets": rulesets.hashes()}, sort_keys=True
    )
    policy_version = f"sha256:{hashlib.sha256(canonical.encode()).hexdigest()[:16]}"
    router = Router(registry, health, cfg.aliases, policy_version, recorder=repo)
    semantic = SemanticValidator(rulesets)
    return GatewayEngine(cfg, registry, router, health, audit, admission, semantic=semantic)


@lru_cache
def get_prompt_registry():
    """加载模板注册表：文件为真相源，启动加载、重启生效；同版不同 hash 拒绝启动。

    目录取环境变量 GATEWAY_PROMPTS，默认 config/prompts。
    """
    import os

    from ..prompts.manager import PromptRegistry

    return PromptRegistry.from_directory(os.environ.get("GATEWAY_PROMPTS", "config/prompts"))
