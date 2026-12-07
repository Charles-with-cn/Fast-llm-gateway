"""API Key 鉴权中间件：Bearer 校验，失败统一走 DomainError 协议（stage=auth）。

双模式：DATABASE_URL 已配置 → DB 模式（api_keys 表哈希查表 + 租户身份）；
未配置 → env 模式（GATEWAY_API_KEYS 明文哈希集合，开发态）。

管理面独立：/admin/* 路径不做 Bearer 校验，由路由层 _require_admin（X-Admin-Key）
独立把关——调用面与管理面是两套身份体系，且避免空表时无法引导首把 Key 的鸡生蛋问题。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from ..domain.errors import DomainError, ErrorCode, Layer, Stage

_PUBLIC_PATHS = {"/health", "/health/providers", "/metrics", "/docs", "/redoc", "/openapi.json"}  # 公开路径白名单


def _hash_key(raw: str) -> str:
    """Key 哈希：存储与比对只用 sha256，明文不落任何存储。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class ApiKeyIdentity:
    """DB 模式鉴权成功的 Key 身份：写 request.state 供租户限流与审计使用。"""

    id: int           # api_keys 主键
    name: str | None  # Key 名称
    rate_limit: int   # 每 Key RPM 上限（作为租户 RPM）


class ApiKeyVerifier:
    """Key 校验器：双模式（DB 查表 / env 哈希集合）。"""

    def __init__(self, session_factory=None) -> None:  # type: ignore[no-untyped-def]
        """初始化：session_factory 非空进入 DB 模式；否则从 GATEWAY_API_KEYS 加载 env 模式哈希集合。"""
        self._session_factory = session_factory
        raw_keys = os.environ.get("GATEWAY_API_KEYS", "")
        self._hashes = {_hash_key(k.strip()) for k in raw_keys.split(",") if k.strip()}

    @property
    def db_mode(self) -> bool:
        """是否为 DB 模式（DATABASE_URL 已配置，查 api_keys 表）。"""
        return self._session_factory is not None

    async def lookup(self, key: str) -> ApiKeyIdentity | None:
        """DB 模式查表：哈希命中且 is_active 返回身份，否则 None。"""
        from sqlalchemy import select

        from ..storage.models import ApiKey

        async with self._session_factory() as session:
            row = await session.scalar(
                select(ApiKey).where(ApiKey.key_hash == _hash_key(key))
            )
            if row is None or not row.is_active:
                return None
            return ApiKeyIdentity(id=row.id, name=row.name, rate_limit=row.rate_limit)

    def verify(self, key: str) -> bool:
        """env 模式校验：集合为空 = 开发模式放行；否则要求哈希命中。"""
        if not self._hashes:
            return True  # 未配置任何 Key：开发模式全放行
        return _hash_key(key) in self._hashes

    @property
    def enforcing(self) -> bool:
        """是否处于强制鉴权模式（DB 模式恒强制；env 模式看是否配置 Key 集合）。"""
        return self.db_mode or bool(self._hashes)


class AuthMiddleware(BaseHTTPMiddleware):
    """鉴权中间件：Bearer Key 校验，失败翻译为 OpenAI 兼容错误体（不重试）。"""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        """白名单/admin 面放行 → 取 Bearer Key → 校验失败返回 401 错误体。"""
        if request.url.path in _PUBLIC_PATHS or request.url.path.startswith("/admin/"):
            # admin 面由路由层 _require_admin（X-Admin-Key）独立把关：
            # 管理面与调用面身份分离，且 DB 空表时首把 Key 可引导（无鸡生蛋）。
            return await call_next(request)
        authorization = request.headers.get("Authorization", "")
        key = authorization.removeprefix("Bearer ").strip()
        verifier: ApiKeyVerifier = request.app.state.api_key_verifier
        if verifier.db_mode:
            # DB 模式：哈希查表 + is_active 校验，身份写 request.state 供租户限流
            identity = await verifier.lookup(key) if key else None
            if identity is None:
                return self._reject(request)
            request.state.api_key_id = identity.id
            request.state.tenant_key = f"key:{identity.id}"
            request.state.tenant_rpm = identity.rate_limit
            return await call_next(request)
        if not verifier.enforcing:
            return await call_next(request)  # 开发模式：未配置 Key 集合，全放行
        if not key or not verifier.verify(key):
            return self._reject(request)
        return await call_next(request)

    def _reject(self, request: Request) -> JSONResponse:
        """鉴权失败：翻译为 OpenAI 兼容 401 错误体。"""
        err = DomainError(
            ErrorCode.INVALID_API_KEY,
            "Invalid or missing API key.",
            layer=Layer.REQUEST,
            stage=Stage.AUTH,
        )
        status, body = err.to_openai_body(getattr(request.state, "request_id", "unknown"))
        return JSONResponse(status_code=status, content=body)
