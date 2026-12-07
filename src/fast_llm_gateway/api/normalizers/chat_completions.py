"""Chat Completions 规范化：外部请求 → 领域模型，领域结果 → OpenAI 响应。"""
from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, AsyncIterator

from ...domain.capabilities import ApiShape, Capabilities, JsonSchemaSupport
from ...domain.errors import DomainError, ErrorCode, Layer
from ...domain.events import (
    ContentDelta,
    Done,
    ErrorEvent,
    MessageStart,
    Notice,
    ReasoningDelta,
    StreamEvent,
    ToolCallDelta,
    UsageEvent,
)
from ...domain.messages import (
    AssistantResult,
    ChatRequest,
    ImageContent,
    Message,
    ResponseFormat as DomainResponseFormat,
    Role,
    TextContent,
    ToolCall as DomainToolCall,
    ToolDefinition,
)
from ...schemas.openai import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    ChoiceMessage,
    CompletionTokensDetails,
    DeltaChoice,
    FunctionDefinition,
    JsonSchemaSpec,
    PromptTokensDetails,
    ResponseFormat,
    Tool,
    ToolCall,
    ToolCallFunction,
    UsageInfo,
)
from ...gateway.token_estimator import fits_budget
from ...prompts.renderer import render_messages

if TYPE_CHECKING:
    from ...prompts.manager import PromptRegistry


def to_domain(req: ChatCompletionRequest, request_id: str) -> ChatRequest:
    """外部协议 → 内部领域模型，纯字段映射，不认识 Provider。"""
    max_output = req.max_completion_tokens or req.max_tokens  # 新旧命名统一为内部字段
    return ChatRequest(
        request_id=request_id,
        requested_model=req.model,
        messages=[_message_to_domain(m) for m in req.messages],
        stream=req.stream,
        temperature=req.temperature,
        top_p=req.top_p,
        max_output_tokens=max_output,
        stop=[req.stop] if isinstance(req.stop, str) else req.stop,
        tools=[
            ToolDefinition(
                name=t.function.name,
                description=t.function.description,
                parameters=t.function.parameters or {},
                strict=t.function.strict,
            )
            for t in req.tools
        ] if req.tools else None,
        tool_choice=req.tool_choice,
        parallel_tool_calls=req.parallel_tool_calls,
        response_format=DomainResponseFormat(
            type=req.response_format.type,
            json_schema=(
                req.response_format.json_schema.model_dump(by_alias=True)
                if req.response_format.json_schema else None
            ),
        ) if req.response_format else None,
        seed=req.seed,
    )


def capability_gaps(req: ChatRequest, caps: Capabilities) -> list[str]:
    """收集请求与能力矩阵的全部缺口（非抛出式），供三级漏斗与路由能力过滤复用。"""
    gaps: list[str] = []

    if ApiShape.CHAT_COMPLETIONS not in caps.api_shapes:
        gaps.append("api_shape:chat_completions")
    if req.response_format:
        if req.response_format.type == "json_schema" and caps.json_schema is not JsonSchemaSupport.NATIVE:
            gaps.append("json_schema")
        if req.response_format.type == "json_object" and caps.json_schema is JsonSchemaSupport.NONE:
            gaps.append("json_object")
    if req.tools and not caps.tools:
        gaps.append("tools")
    if req.parallel_tool_calls and not caps.parallel_tools:
        gaps.append("parallel_tools")
    if any(_message_has_image(m) for m in req.messages) and not caps.vision:
        gaps.append("vision")

    return gaps


def check_capabilities(req: ChatRequest, caps: Capabilities) -> None:
    """能力校验（三级漏斗 L3）：收集全部能力缺口，一次性拒绝并列出。"""
    gaps = capability_gaps(req, caps)

    if gaps:
        raise DomainError(
            ErrorCode.UNSUPPORTED_CAPABILITY,
            f"Model '{req.requested_model}' does not support: {', '.join(gaps)}.",
            layer=Layer.REQUEST,
            capability=",".join(gaps),
        )


def from_domain(result: AssistantResult) -> ChatCompletionResponse:
    """领域聚合结果 → OpenAI 非流式响应，model = resolved_model。"""
    message = result.message
    return ChatCompletionResponse(
        id=f"chatcmpl-{message.id if hasattr(message, 'id') else 'gw'}",
        created=int(time.time()),
        model=result.resolved_model,
        choices=[
            Choice(
                message=ChoiceMessage(
                    content=message.content if isinstance(message.content, str) else None,
                    tool_calls=[
                        ToolCall(
                            id=tc.id,
                            function=ToolCallFunction(name=tc.name, arguments=tc.arguments),
                        )
                        for tc in (message.tool_calls or [])
                    ] or None,
                ),
                finish_reason=result.finish_reason,
            )
        ],
        usage=_usage_to_info(result.usage) if result.usage else None,
    )


def _usage_to_info(usage) -> UsageInfo:  # type: ignore[no-untyped-def]
    """领域用量 → 外部 UsageInfo：映射缓存命中/推理思维链细目。"""
    return UsageInfo(
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        total_tokens=usage.total_tokens,
        prompt_tokens_details=PromptTokensDetails(cached_tokens=usage.cached_tokens),
        completion_tokens_details=CompletionTokensDetails(reasoning_tokens=usage.reasoning_tokens),
    )


async def _encode_events(stream: AsyncIterator[StreamEvent]) -> AsyncIterator[str]:
    """领域事件流 → OpenAI chunk SSE 字节流（内部实现）；ErrorEvent 翻译为 error 事件后终止。"""
    chunk_id = f"chatcmpl-gw"
    created = int(time.time())
    resolved_model = ""
    async for event in stream:
        if isinstance(event, MessageStart):
            resolved_model = event.resolved_model
            chunk = ChatCompletionChunk(
                id=chunk_id, created=created, model=resolved_model,
                choices=[DeltaChoice(delta=ChoiceMessage(content=None))],
            )
            yield f"data: {chunk.model_dump_json()}\n\n"
        elif isinstance(event, ReasoningDelta):
            # 思维链增量：delta.reasoning_content 出站（OpenAI 兼容扩展，content 为 null，标准 SDK 无感忽略）
            chunk = ChatCompletionChunk(
                id=chunk_id, created=created, model=resolved_model,
                choices=[DeltaChoice(delta=ChoiceMessage(reasoning_content=event.text))],
            )
            yield f"data: {chunk.model_dump_json()}\n\n"
        elif isinstance(event, ContentDelta):
            chunk = ChatCompletionChunk(
                id=chunk_id, created=created, model=resolved_model,
                choices=[DeltaChoice(delta=ChoiceMessage(content=event.text))],
            )
            yield f"data: {chunk.model_dump_json()}\n\n"
        elif isinstance(event, ToolCallDelta):
            chunk = ChatCompletionChunk(
                id=chunk_id, created=created, model=resolved_model,
                choices=[DeltaChoice(delta=ChoiceMessage(
                    tool_calls=[ToolCall(
                        id=event.id or "",
                        function=ToolCallFunction(name=event.name or "", arguments=event.arguments_delta),
                    )],
                ))],
            )
            yield f"data: {chunk.model_dump_json()}\n\n"
        elif isinstance(event, UsageEvent):
            chunk = ChatCompletionChunk(
                id=chunk_id, created=created, model=resolved_model,
                choices=[],
                usage=_usage_to_info(event.usage),
            )
            yield f"data: {chunk.model_dump_json()}\n\n"
        elif isinstance(event, Notice):
            # 通知编码为 SSE 注释行：标准 SDK 完全无感，自有调用方解析原始流做"正在重试"提示
            payload = json.dumps({"type": "notice", "reason": event.reason, "attempt": event.attempt}, ensure_ascii=False)
            yield f": {payload}\n\n"
        elif isinstance(event, Done):
            chunk = ChatCompletionChunk(
                id=chunk_id, created=created, model=resolved_model,
                choices=[DeltaChoice(delta=ChoiceMessage(), finish_reason=event.finish_reason)],
            )
            yield f"data: {chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
        elif isinstance(event, ErrorEvent):
            # 流式中途失败：发送 error 事件后终止，不重试不 fallback
            payload = json.dumps({"error": {"code": event.code, "message": event.message, "layer": event.layer}})
            yield f"event: error\ndata: {payload}\n\n"
            yield "data: [DONE]\n\n"


async def to_sse(stream: AsyncIterator[StreamEvent]) -> AsyncIterator[str]:
    """事件流 → SSE 帧入口；兜底捕获首 chunk 前逃出的事件流终态 DomainError（如重试耗尽），转 error 帧后以 [DONE] 终止。"""
    try:
        async for frame in _encode_events(stream):
            yield frame
    except DomainError as err:
        # 与 ErrorEvent 分支同格式：OpenAI 兼容 error 帧 + [DONE]
        payload = json.dumps({"error": {"code": err.code.value, "message": err.message, "layer": err.layer.value}})
        yield f"event: error\ndata: {payload}\n\n"
        yield "data: [DONE]\n\n"


def _message_to_domain(msg: ChatMessage) -> Message:
    """外部消息 → 领域消息。"""
    content: str | list | None
    if isinstance(msg.content, list):
        content = [
            TextContent(text=part.text) if part.type == "text"
            else ImageContent(image_url=part.image_url.url, detail=part.image_url.detail)
            for part in msg.content
        ]
    else:
        content = msg.content
    return Message(
        role=Role(msg.role),
        content=content,
        name=msg.name,
        tool_call_id=msg.tool_call_id,
        tool_calls=[
            DomainToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments)
            for tc in (msg.tool_calls or [])
        ] or None,
    )


def _message_has_image(msg: Message) -> bool:
    """判断消息是否包含图像内容块。"""
    if isinstance(msg.content, list):
        return any(isinstance(c, ImageContent) for c in msg.content)
    return False


def expand_prompt_request(req: ChatCompletionRequest, registry: PromptRegistry, timer=None) -> ChatCompletionRequest:  # type: ignore[no-untyped-def]
    """Prompt 模式展开：Bundle 解析 → 变量校验 → 渲染 → context 预算 → 回填 messages。

    - prompt 与 messages 同传 → prompt_conflict（唯一冲突规则）
    - 渲染产物回填为新请求对象，后续走统一规范化链路（to_domain 不变）
    - Bundle 的 output_schema / tools 在请求未显式提供时回填（驱动 L4 两层保证）
    - timer 非空时在渲染首尾打点（render_start/render_end），用于 prompt_render_ms 分层
    """
    if req.prompt is None:
        return req                                  # Messages API 模式：原样返回
    if req.messages:
        raise DomainError(
            ErrorCode.PROMPT_CONFLICT,
            "Cannot pass both 'messages' and 'prompt' in one request.",
            layer=Layer.REQUEST,
        )
    if timer is not None:
        timer.mark("render_start")

    bundle = registry.get(req.prompt.name, req.prompt.version)      # 未命中 → prompt_not_found
    registry.validate_variables(bundle, req.prompt.variables)       # 变量校验 → 400
    messages = render_messages(bundle, req.prompt.variables)        # 严格渲染
    if timer is not None:
        timer.mark("render_end")

    # Context 预算守门：估算 × 1.1，超预算拒绝，不进上游
    if bundle.meta.max_context_tokens is not None:
        max_out = req.max_completion_tokens or req.max_tokens
        if not fits_budget(messages, max_out, bundle.meta.max_context_tokens):
            raise DomainError(
                ErrorCode.PROMPT_CONTEXT_EXCEEDED,
                f"Rendered prompt exceeds context budget ({bundle.meta.max_context_tokens} tokens).",
                layer=Layer.REQUEST,
            )

    update: dict = {"messages": [_to_schema_message(m) for m in messages]}
    if bundle.meta.output_schema and req.response_format is None:
        update["response_format"] = ResponseFormat(
            type="json_schema",
            json_schema=JsonSchemaSpec(
                name=bundle.meta.output_schema.name,
                schema=bundle.meta.output_schema.schema_,
                strict=bundle.meta.output_schema.strict,
            ),
        )
    if bundle.meta.tools and req.tools is None:
        update["tools"] = [
            Tool(function=FunctionDefinition(
                name=t.name, description=t.description, parameters=t.parameters, strict=t.strict,
            )) for t in bundle.meta.tools
        ]
    return req.model_copy(update=update)


def _to_schema_message(msg: Message) -> ChatMessage:
    """领域 Message → 外部 ChatMessage 反向映射：str 原样，内容块转 TextPart/ImageUrlPart。"""
    from ...schemas.openai import ImageUrl, ImageUrlPart, TextPart

    content = msg.content
    if isinstance(content, list):
        content = [
            TextPart(type="text", text=part.text) if not isinstance(part, ImageContent)
            else ImageUrlPart(type="image_url", image_url=ImageUrl(url=part.image_url, detail=part.detail))
            for part in content
        ]
    return ChatMessage(role=msg.role.value, content=content, name=msg.name, tool_call_id=msg.tool_call_id)
