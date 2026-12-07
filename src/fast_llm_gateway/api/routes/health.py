"""健康检查与指标端点（不带 /v1 前缀，直接挂根路径）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from ..deps import Gateway, get_gateway

router = APIRouter(tags=["ops"])


@router.get("/health", summary="健康检查")
async def health() -> dict:
    """健康检查探针：仅报告进程存活，不探测上游。"""
    return {"status": "ok"}


@router.get("/health/providers", summary="端点健康快照")
async def health_providers(gateway: Gateway = Depends(get_gateway)) -> list[dict]:
    """端点健康快照：状态/健康分/p50_ttft/探测元数据（无探测数据时为 null）。"""
    return gateway.health_snapshot()


@router.get("/metrics", summary="Prometheus 指标")
async def metrics() -> Response:
    """Prometheus 指标出口（文本格式）。"""
    from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
