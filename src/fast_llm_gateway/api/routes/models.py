"""GET /v1/models：列出可用逻辑模型名（别名），不暴露上游真实模型名。"""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/v1", tags=["openai"])


@router.get("/models")
async def list_models() -> dict:
    """返回逻辑模型别名列表。占位实现：配置加载模块落地后接入别名注册表。"""
    return {"object": "list", "data": []}
