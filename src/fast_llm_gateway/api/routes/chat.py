"""POST /v1/chat/completions：Chat Completions 兼容端点（流式/非流式）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from ..deps import Gateway, get_config, get_gateway, get_prompt_registry
from ..normalizers import chat_completions as norm
from ...domain.errors import DomainError, ErrorCode, Layer
from ...schemas.openai import ChatCompletionRequest, ChatCompletionResponse

router = APIRouter(prefix="/v1", tags=["openai"])


@router.post("/chat/completions", response_model=ChatCompletionResponse, summary="对话补全（Messages/Prompt 双模式）")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    gateway: Gateway = Depends(get_gateway),
    registry=Depends(get_prompt_registry),  # type: ignore[no-untyped-def]
    cfg=Depends(get_config),  # type: ignore[no-untyped-def]
) -> ChatCompletionResponse | StreamingResponse:
    """Chat Completions 端点：幂等去重 → Prompt 模式展开 → 三级漏斗 → 规范化 → 网关调度。"""
    request_id: str = request.state.request_id
    run_id: str | None = getattr(request.state, "run_id", None)
    step_id: str | None = getattr(request.state, "step_id", None)
    # 租户身份：鉴权中间件（DB 模式）写入；env/开发模式为默认租户
    tenant_key: str = getattr(request.state, "tenant_key", "default")
    tenant_rpm: int | None = getattr(request.state, "tenant_rpm", None)

    # 幂等处理（仅带 Idempotency-Key 头时）：重放 / single-flight / 注册新键
    idem_key = request.headers.get("Idempotency-Key")
    idem_record = None
    store = None
    if idem_key:
        from ..idempotency import request_fingerprint

        store = request.app.state.idempotency
        idem_record, idem_owner = await store.check(
            idem_key,
            request_fingerprint(body.model_dump(mode="json")),
            body.stream,
        )
        if idem_record.status == "completed":
            return idem_record.response              # 重放已存响应
        if not idem_owner:
            return await idem_record.waiter          # single-flight：等待在途同键请求

    try:
        # 别名预检：未知别名在响应创建前以正常异常拒绝，避免流式路径 200 已发后 ASGI 裸崩（与 Router 同错误码/消息）
        if body.model not in cfg.aliases:
            raise DomainError(
                ErrorCode.UNKNOWN_MODEL_ALIAS,
                f"Unknown model alias '{body.model}'. See GET /v1/models.",
                layer=Layer.REQUEST,
            )
        # prompt_info 先取（expand 后 body 被替换，原对象的 prompt 引用不可复用）
        prompt_info = None
        if body.prompt:
            bundle = registry.get(body.prompt.name, body.prompt.version)
            prompt_info = {
                "name": body.prompt.name,
                "version": body.prompt.version,
                "hash": bundle.content_hash,
            }
        body = norm.expand_prompt_request(body, registry)
        domain_req = norm.to_domain(body, request_id)
        if body.stream:
            return StreamingResponse(
                norm.to_sse(gateway.chat_stream(domain_req, run_id, step_id, prompt_info, tenant_key, tenant_rpm)),
                media_type="text/event-stream",
                headers={"X-Gateway-Requested-Model": body.model},
            )
        result = await gateway.chat(domain_req, run_id, step_id, prompt_info, tenant_key, tenant_rpm)
        response = norm.from_domain(result)
        if idem_record is not None:
            await store.complete(
                idem_record,
                response.model_dump(mode="json"),
                provider_request_id=None,  # 非流式路径经 collect 聚合，对账 ID 待 Trace 侧关联
            )
        return response
    except Exception:
        if idem_record is not None:
            await store.fail(idem_record)  # 唤醒 single-flight 等待者并标记失败
        raise
