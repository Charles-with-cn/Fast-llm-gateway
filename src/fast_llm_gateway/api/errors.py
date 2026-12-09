"""异常处理器：三级校验漏斗的失败统一翻译为 OpenAI 兼容错误体。"""
from __future__ import annotations

import logging

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..domain.errors import ERROR_HTTP_MAP, DomainError, ErrorCode
from ..schemas.openai import KNOWN_UNSUPPORTED_PARAMS
from ..schemas.responses import KNOWN_UNSUPPORTED_RESPONSES_PARAMS

logger = logging.getLogger(__name__)

# 两种形态的"OpenAI 有但网关不支持"词汇合并（L2 词汇校验归类用）
_KNOWN_UNSUPPORTED = KNOWN_UNSUPPORTED_PARAMS | KNOWN_UNSUPPORTED_RESPONSES_PARAMS

# 前置拒绝统一留痕白名单：normalizer 层拒绝（模板四码 + L2 词汇）。
# L1 语法（invalid_request）与 401 鉴权维持日志口径，不留痕。
_AUDITABLE_REJECTIONS: set[ErrorCode] = {
    ErrorCode.PROMPT_NOT_FOUND,
    ErrorCode.PROMPT_VARIABLE_INVALID,
    ErrorCode.PROMPT_CONTEXT_EXCEEDED,
    ErrorCode.PROMPT_CONFLICT,
    ErrorCode.UNSUPPORTED_PARAMETER,
}


async def _record_front_door_rejection(request: Request, code: ErrorCode) -> None:
    """normalizer 层拒绝统一留痕：白名单错误码落一条无端点 REJECTED trace。

    故障隔离：留痕失败只记日志，绝不影响错误响应返回；
    body 解析失败/缺 model（L1 畸形）或无数据库时自然豁免除留痕。
    """
    try:
        if code not in _AUDITABLE_REJECTIONS:
            return
        try:
            body = await request.json()
        except Exception:
            return  # L1 畸形请求：body 不可解析，自然豁免
        requested_model = body.get("model") if isinstance(body, dict) else None
        if not requested_model:
            return
        from . import deps

        session_factory = deps.get_session_factory()
        if session_factory is None:
            return  # 未配置数据库：维持日志口径
        from ..audit.logger import TraceRecord
        from ..storage.repositories.audit_repo import PgAuditRepo

        await PgAuditRepo(session_factory).insert(TraceRecord(
            call_id=getattr(request.state, "request_id", "unknown"),
            requested_model=requested_model,
            terminal_state="rejected",
            error_code=code.value,
            error_http_status=ERROR_HTTP_MAP[code][0],
        ))
    except Exception:
        logger.warning("front-door rejection audit failed", exc_info=True)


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
        # L2 词汇拒绝统一留痕（无端点 REJECTED trace；故障隔离不影响响应）
        await _record_front_door_rejection(request, ErrorCode.UNSUPPORTED_PARAMETER)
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
    # normalizer 层拒绝统一留痕（白名单内模板/L2 错误码；路由层与 429 已由引擎留痕，不在此重复）
    await _record_front_door_rejection(request, exc.code)
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse(status_code=status, content=body, headers=headers)
