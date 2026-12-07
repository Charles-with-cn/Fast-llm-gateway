"""FastAPI 应用入口：装配路由、异常处理器、生命周期与 request_id 中间件。"""
from __future__ import annotations

from dotenv import load_dotenv

# .env 自动加载（开发便利）：必须早于一切 os.environ 读取。
# override=False：.env 是兜底默认值，真实环境变量永远优先——生产机密不被本地文件顶替；
# 文件不存在时静默跳过。
load_dotenv()

import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.security import APIKeyHeader, HTTPBearer
from starlette.middleware.base import BaseHTTPMiddleware

from .api.deps import get_session_factory
from .api.errors import domain_error_handler, validation_error_handler
from .api.idempotency import IdempotencyStore
from .api.routes import admin, chat, health, models, responses
from .domain.errors import DomainError
from .middleware.auth import ApiKeyVerifier, AuthMiddleware
from .storage.repositories.idempotency_repo import PgIdempotencyStore


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    """生命周期：startup 按需启动主动健康探测器；shutdown 取消探测并释放数据库连接池。"""
    import asyncio
    import os

    prober = None
    prober_task = None
    # 主动健康探测：默认关闭；开启后复用现有配置加载结果与 engine 的 HealthTracker
    from .api.deps import get_gateway
    from .core.config import load_config

    cfg, _ = load_config(os.environ.get("GATEWAY_CONFIG", "config/config.yaml"))
    if cfg.health.probe.enabled:
        from .gateway.prober import HealthProber

        gateway = get_gateway()  # lru_cache：与请求链路同一实例，共享 HealthTracker
        prober = HealthProber(gateway.health_tracker, cfg.providers, cfg.health.probe)  # type: ignore[attr-defined]
        prober_task = asyncio.create_task(prober.run())
    yield
    if prober_task is not None:
        prober_task.cancel()
        try:
            await prober_task
        except asyncio.CancelledError:
            pass
    if prober is not None:
        await prober.aclose()
    factory = get_session_factory()
    if factory is not None:
        await factory.kw["bind"].dispose()  # 释放异步 engine 连接池


app = FastAPI(
    title="Fast-llm-Gateway",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None,   # 默认文档禁用：资源引用 cdn.jsdelivr.net，国内不可达，下方替换为国内镜像
    redoc_url=None,
)


# Swagger UI / ReDoc 资源改用国内 CDN（jsdelivr 国内常被阻断导致 /docs 白屏）
_SWAGGER_JS = "https://cdn.staticfile.org/swagger-ui/5.11.0/swagger-ui-bundle.js"
_SWAGGER_CSS = "https://cdn.staticfile.org/swagger-ui/5.11.0/swagger-ui.css"
_REDOC_JS = "https://registry.npmmirror.com/redoc/2.1.5/files/bundles/redoc.standalone.js"


# Swagger 授权方案声明：仅声明进 OpenAPI 使 Swagger UI 显示 Authorize 按钮。
# auto_error=False 不做任何校验——鉴权仍由 AuthMiddleware 单一执行，此处只为文档与调试体验。
_bearer_scheme = HTTPBearer(auto_error=False, description="网关 API Key（粘贴 Key 本体，自动加 Bearer 前缀）")
_admin_key_scheme = APIKeyHeader(name="X-Admin-Key", auto_error=False, description="管理接口引导 Key")


@app.get("/docs", include_in_schema=False)
async def swagger_ui():  # type: ignore[no-untyped-def]
    """Swagger UI 文档页：资源引用国内 staticfile 镜像；授权信息刷新后保留。"""
    from fastapi.openapi.docs import get_swagger_ui_html

    return get_swagger_ui_html(
        openapi_url=app.openapi_url or "/openapi.json",
        title=f"{app.title} - Swagger UI",
        swagger_js_url=_SWAGGER_JS,
        swagger_css_url=_SWAGGER_CSS,
        swagger_ui_parameters={"persistAuthorization": True},  # 刷新页面授权不丢失
    )


@app.get("/redoc", include_in_schema=False)
async def redoc():  # type: ignore[no-untyped-def]
    """ReDoc 文档页：资源引用 npmmirror 国内镜像。"""
    from fastapi.openapi.docs import get_redoc_html

    return get_redoc_html(
        openapi_url=app.openapi_url or "/openapi.json",
        title=f"{app.title} - ReDoc",
        redoc_js_url=_REDOC_JS,
    )

# 模块级装配：存储双模式——DATABASE_URL 已配置用 PG 版（鉴权查表 + 幂等落库），否则内存/env 版
_session_factory = get_session_factory()
app.state.db_session_factory = _session_factory
app.state.api_key_verifier = ApiKeyVerifier(_session_factory)
app.state.idempotency = (
    PgIdempotencyStore(_session_factory) if _session_factory is not None else IdempotencyStore()
)


async def request_id_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
    """生成/透传 request_id，贯穿审计与错误响应；透传 Harness 关联头。"""
    request.state.request_id = request.headers.get("X-Request-Id") or f"req_{uuid.uuid4().hex[:24]}"
    # Harness 关联头透传，只记录不解释
    request.state.run_id = request.headers.get("X-Run-Id")
    request.state.step_id = request.headers.get("X-Step-Id")
    return await call_next(request)


# 三级校验漏斗失败与领域错误的统一翻译
app.add_exception_handler(RequestValidationError, validation_error_handler)  # type: ignore[arg-type]
app.add_exception_handler(DomainError, domain_error_handler)  # type: ignore[arg-type]

# 中间件顺序（Starlette 后注册者为最外层）：auth 内层，request_id 最外层
app.add_middleware(AuthMiddleware)
app.add_middleware(BaseHTTPMiddleware, dispatch=request_id_middleware)

# 受保护路由挂载安全方案声明（Swagger Authorize 按钮生效；公开路由不挂）
app.include_router(chat.router, dependencies=[Depends(_bearer_scheme)])
app.include_router(responses.router, dependencies=[Depends(_bearer_scheme)])
app.include_router(models.router, dependencies=[Depends(_bearer_scheme)])
app.include_router(admin.router, dependencies=[Depends(_admin_key_scheme)])
app.include_router(health.router)
