"""异常处理器：三级校验漏斗的失败统一翻译为 OpenAI 兼容错误体。"""
from __future__ import annotations

import logging

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..domain.errors import DomainError
from ..schemas.openai import KNOWN_UNSUPPORTED_PARAMS
from ..schemas.responses import KNOWN_UNSUPPORTED_RESPONSES_PARAMS

logger = logging.getLogger(__name__)

# 两种形态的"OpenAI 有但网关不支持"词汇合并（L2 词汇校验归类用）
_KNOWN_UNSUPPORTED = KNOWN_UNSUPPORTED_PARAMS | KNOWN_UNSUPPORTED_RESPONSES_PARAMS


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """L1 语法 + L2 词汇：Pydantic 错误 → OpenAI 兼容错误体，一次列出全部问题字段。"""
    request_id = getattr(request.state, "request_id", "unknown")
    extras: list[str] = []
    invalids: list[str] = []

    for err in exc.errors():
        field = ".".join(str(loc) for loc in err["loc"] if loc != "body")
        if err["type"] == "extra_forbidden":
            extras.append(field)
        else:
            invalids.append(field)

    if extras:
        # 区分"OpenAI 有但网关不支持"与完全未知字段（疑似拼写错误）
        known = [f for f in extras if f in _KNOWN_UNSUPPORTED]
        unknown = [f for f in extras if f not in _KNOWN_UNSUPPORTED]
        parts = []
        if known:
            parts.append(f"parameters not supported by this gateway: {', '.join(known)}")
        if unknown:
            parts.append(f"unrecognized parameters: {', '.join(unknown)}")
        logger.warning(
            "request rejected: code=unsupported_parameter http=400 request_id=%s params=%s",
            request_id, extras,
        )
        return JSONResponse(status_code=400, content={"error": {
            "type": "invalid_request_error",
            "code": "unsupported_parameter",
            "message": f"Unsupported parameters: {'; '.join(parts)}.",
            "unsupported_params": extras,
            "request_id": request_id,
        }})

    logger.warning(
        "request rejected: code=invalid_request http=400 request_id=%s params=%s",
        request_id, invalids,
    )
    return JSONResponse(status_code=400, content={"error": {
        "type": "invalid_request_error",
        "code": "invalid_request",
        "message": f"Invalid request parameters: {', '.join(invalids)}.",
        "params": invalids,
        "request_id": request_id,
    }})


async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
    """DomainError → OpenAI 兼容错误体，限流时携带 Retry-After。"""
    request_id = getattr(request.state, "request_id", "unknown")
    status, body = exc.to_openai_body(request_id)
    # 统一留痕：所有请求级拒绝（未知别名/限流/能力缺口等）控制台单行 warning，可按 request_id 检索
    logger.warning(
        "request rejected: code=%s http=%s request_id=%s message=%s detail=%s",
        exc.code.value, status, request_id, exc.message, exc.detail or None,
    )
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse(status_code=status, content=body, headers=headers)
