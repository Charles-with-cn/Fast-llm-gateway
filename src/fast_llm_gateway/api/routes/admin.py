"""管理接口：审计查询、聚合统计、Prompt 注册表查询、API 密钥发放。

密钥接口鉴权：GATEWAY_ADMIN_KEY 引导（X-Admin-Key 头）；未配置时接口关闭（404），防裸奔。
"""
from __future__ import annotations

import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..deps import get_prompt_registry
from ...middleware.auth import _hash_key
from ...storage.models import ApiKey

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/prompts", summary="Prompt 注册表查询")
async def list_prompts(registry=Depends(get_prompt_registry)) -> list[dict]:  # type: ignore[no-untyped-def]
    """列出模板注册表全部条目（name/version/content_hash），只读不写。"""
    return registry.list()


def _require_admin(request: Request) -> None:
    """管理接口鉴权：GATEWAY_ADMIN_KEY 未配置 → 接口关闭（404）；配置后要求 X-Admin-Key 匹配。"""
    admin_key = os.environ.get("GATEWAY_ADMIN_KEY")
    if not admin_key:
        raise HTTPException(status_code=404, detail="Admin API is disabled.")
    if request.headers.get("X-Admin-Key") != admin_key:
        raise HTTPException(status_code=401, detail="Invalid admin key.")


def _session_factory(request: Request):  # type: ignore[no-untyped-def]
    """取数据库会话工厂：未配置 DATABASE_URL 时密钥接口不可用（503）。"""
    factory = getattr(request.app.state, "db_session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Storage is not configured (DATABASE_URL).")
    return factory


class CreateKeyRequest(BaseModel):
    """创建密钥请求体。"""

    name: str = Field(min_length=1, max_length=128, description="密钥名称（标识调用方）")
    rate_limit: int = Field(default=60, gt=0, description="该密钥的租户 RPM 上限")


@router.post("/keys", status_code=201, summary="创建 API 密钥")
async def create_key(
    body: CreateKeyRequest,
    request: Request,
    _: None = Depends(_require_admin),
) -> dict:
    """创建 API 密钥：明文仅本次响应返回一次，库中只存 sha256 哈希。"""
    factory = _session_factory(request)
    raw_key = f"gw-{secrets.token_urlsafe(24)}"
    async with factory() as session:
        row = ApiKey(
            key_hash=_hash_key(raw_key),
            name=body.name,
            rate_limit=body.rate_limit,
            is_active=True,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return {"id": row.id, "key": raw_key, "name": row.name, "rate_limit": row.rate_limit}


@router.get("/keys", summary="密钥列表")
async def list_keys(request: Request, _: None = Depends(_require_admin)) -> list[dict]:
    """列出全部密钥：id/name/rate_limit/is_active（不含哈希，更不含明文）。"""
    factory = _session_factory(request)
    async with factory() as session:
        rows = (await session.scalars(select(ApiKey).order_by(ApiKey.id))).all()
    return [
        {"id": row.id, "name": row.name, "rate_limit": row.rate_limit, "is_active": row.is_active}
        for row in rows
    ]


@router.post("/keys/{key_id}/deactivate", summary="停用密钥")
async def deactivate_key(
    key_id: int,
    request: Request,
    _: None = Depends(_require_admin),
) -> dict:
    """停用密钥：is_active 置 False，DB 模式鉴权即刻拒绝该 Key。"""
    factory = _session_factory(request)
    async with factory() as session:
        row = await session.get(ApiKey, key_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Key not found.")
        row.is_active = False
        await session.commit()
    return {"id": key_id, "is_active": False}
