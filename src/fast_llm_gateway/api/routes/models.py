"""GET /v1/models：列出可用逻辑模型名（别名），不暴露上游真实模型名。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends

from ..deps import get_config

router = APIRouter(prefix="/v1", tags=["openai"])

_START_TS = int(time.time())  # 进程启动时间戳：列表 created 字段恒定，不随请求变化


@router.get("/models", summary="列出可用逻辑模型别名")
async def list_models(cfg=Depends(get_config)) -> dict:  # type: ignore[no-untyped-def]
    """返回逻辑模型别名列表（OpenAI 兼容格式），上游真实模型名/供应商名不外泄。"""
    return {
        "object": "list",
        "data": [
            {
                "id": alias,
                "object": "model",
                "created": _START_TS,
                "owned_by": "fast-llm-gateway",
            }
            for alias in sorted(cfg.aliases)
        ],
    }
