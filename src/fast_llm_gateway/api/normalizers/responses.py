"""Responses 规范化：外部请求 → 领域模型；领域结果/事件 → Responses 协议出站编码。

仅发往原生支持 Responses 的 Provider。出站编码与 chat_completions 同构：
to_sse 内部状态机维护 response_id（request_id 语义）、item_id、output_index、
content_part 开闭状态与 usage 缓存；from_domain 产出与 completed 帧内一致的对象。
"""
from __future__ import annotations

import json
import time
from typing import AsyncIterator

from ...domain.capabilities import Capabilities, JsonSchemaSupport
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
    Message,
    ResponseFormat as DomainResponseFormat,
    ResponsesRequest,
    Role,
    ToolDefinition,
    Usage,
)
from ...schemas.responses import ResponsesApiRequest


def to_domain(req: ResponsesApiRequest, request_id: str) -> ResponsesRequest:
    """外部 Responses 请求 → 领域模型，纯字段映射。"""
    return ResponsesRequest(
        request_id=request_id,
        requested_model=req.model,
        input=[Message(role=Role(m.role), content=m.content if isinstance(m.content, str) else None)
               for m in req.input] if isinstance(req.input, list) else req.input,
        instructions=req.instructions,
        stream=req.stream,
        max_output_tokens=req.max_output_tokens,
        temperature=req.temperature,
        top_p=req.top_p,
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
        text_format=(
            DomainResponseFormat(
                type=req.text.format.type,
                json_schema=(
                    {"name": req.text.format.name, "schema": req.text.format.schema_,
                     "description": req.text.format.description, "strict": req.text.format.strict}
                    if req.text.format.type == "json_schema" else None
                ),
            )
            if req.text and req.text.format.type != "text" else None
        ),
    )


def capability_gaps(req: ResponsesRequest, caps: Capabilities) -> list[str]:
    """收集请求与能力矩阵的全部缺口（非抛出式），供三级漏斗与路由能力过滤复用。"""
    gaps: list[str] = []
    # api_shape 不再作为缺口：缺客户端形态的端点由引擎桥接翻译（原生优先），真能力缺口（tools 等）仍在此拒绝
    if req.tools and not caps.tools:
        gaps.append("tools")
    if req.text_format:
        # 结构化能力门（与 chat 同口径）：json_schema 需 NATIVE，json_object 拒绝 NONE
        if req.text_format.type == "json_schema" and caps.json_schema is not JsonSchemaSupport.NATIVE:
            gaps.append("json_schema")
        if req.text_format.type == "json_object" and caps.json_schema is JsonSchemaSupport.NONE:
            gaps.append("json_object")
    return gaps


def check_capabilities(req: ResponsesRequest, caps: Capabilities) -> None:
    """能力校验：api_shape 已由桥接层兜底（不再硬拒），其余缺口一次性列出并拒绝。"""
    gaps = capability_gaps(req, caps)

    if gaps:
        raise DomainError(
            ErrorCode.UNSUPPORTED_CAPABILITY,
            f"Model '{req.requested_model}' does not support: {', '.join(gaps)}.",
            layer=Layer.REQUEST,
            capability=",".join(gaps),
        )


def _usage_obj(usage: Usage) -> dict:
    """领域用量 → Responses usage 对象（含 cached/reasoning 细目）。"""
    return {
        "input_tokens": usage.prompt_tokens,
        "input_tokens_details": {"cached_tokens": usage.cached_tokens},
        "output_tokens": usage.completion_tokens,
        "output_tokens_details": {"reasoning_tokens": usage.reasoning_tokens},
        "total_tokens": usage.total_tokens,
    }


def _text_part(text: str) -> dict:
    """构造 output_text 内容分片对象。"""
    return {"type": "output_text", "text": text, "annotations": []}


def _message_item(item_id: str, text: str, status: str) -> dict:
    """构造 message 输出项对象（非流式与流式 completed 共用，保证结构一致）。"""
    return {
        "id": item_id,
        "type": "message",
        "status": status,
        "role": "assistant",
        "content": [_text_part(text)] if status == "completed" else [],
    }


def _function_call_item(tc_id: str, name: str, arguments: str) -> dict:
    """构造 function_call 输出项对象。"""
    return {
        "id": tc_id,
        "type": "function_call",
        "status": "completed",
        "call_id": tc_id,
        "name": name,
        "arguments": arguments,
    }


def _reasoning_item(item_id: str, text: str, status: str) -> dict:
    """构造 reasoning 输出项对象（思维链独立输出项，summary 为聚合全文分片）。"""
    return {
        "id": item_id,
        "type": "reasoning",
        "status": status,
        "summary": [{"type": "summary_text", "text": text}] if status == "completed" else [],
    }


def _response_object(
    response_id: str,
    created_at: int,
    model: str,
    status: str,
    output: list[dict] | None = None,
    usage: Usage | None = None,
    error: dict | None = None,
) -> dict:
    """构造完整 response 对象（completed 帧内与非流式响应共用同一结构）。"""
    return {
        "id": response_id,
        "object": "realtime.response",
        "created_at": created_at,
        "status": status,
        "model": model,
        "output": output or [],
        "usage": _usage_obj(usage) if usage else None,
        "error": error,
    }


def from_domain(result: AssistantResult, response_id: str = "resp-gw") -> dict:
    """领域聚合结果 → Responses 非流式 response 对象（结构与 completed 帧内一致）。"""
    message = result.message
    item_id = f"{response_id}-msg"
    output: list[dict] = []
    text = message.content if isinstance(message.content, str) else ""
    if text:
        output.append(_message_item(item_id, text, "completed"))
    for tc in (message.tool_calls or []):
        output.append(_function_call_item(tc.id, tc.name, tc.arguments))
    return _response_object(
        response_id=response_id,
        created_at=int(time.time()),
        model=result.resolved_model,
        status="completed",
        output=output,
        usage=result.usage,
    )


async def _encode_events(
    stream: AsyncIterator[StreamEvent],
    *,
    response_id: str = "resp-gw",
) -> AsyncIterator[str]:
    """领域事件流 → Responses 事件 SSE 状态机（内部实现）。

    帧序列：created → 懒开启输出项 → 增量帧 → 收尾帧 → completed。
    懒开启：MessageStart 只发 created；output_item.added + content_part.added 推迟到
    首个 ContentDelta（无思维链时帧序列与旧版逐帧一致，仅开启帧位置后移）。
    思维链：ReasoningDelta 编码为独立 reasoning 输出项（先想后答），首个内容事件时
    part.done（聚合全文）+ item.done 收尾；completed.output = [reasoning, message]。
    UsageEvent 不发帧（缓存并入 completed）；Notice 编码为 SSE 注释行；
    ErrorEvent 发 failed 帧后终止（detail/内部信息不外发）。
    """
    created_at = int(time.time())
    item_id = f"{response_id}-msg"
    reasoning_id = f"{response_id}-rs"
    model = ""
    text_parts: list[str] = []
    usage: Usage | None = None
    next_index = 0                     # 输出项序号分配器：reasoning/message 懒开启时领取
    reasoning_open = False             # reasoning 输出项开启中（待首个内容事件收尾）
    reasoning_index = 0                # reasoning 输出项序号（懒开启时领取）
    reasoning_parts: list[str] = []    # 思维链聚合
    message_open = False               # message 输出项已开启
    message_index = 0                  # message 输出项序号（懒开启时领取，开启后各帧统一使用）

    def _frame(payload: dict) -> str:
        """单帧编码：data 行 + 空行。"""
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def _message_open_frames() -> list[str]:
        """message 输出项懒开启两帧：output_item.added + content_part.added。"""
        return [
            _frame({
                "type": "response.output_item.added",
                "output_index": message_index,
                "item": _message_item(item_id, "", "in_progress"),
            }),
            _frame({
                "type": "response.content_part.added",
                "item_id": item_id,
                "output_index": message_index,
                "content_index": 0,
                "part": _text_part(""),
            }),
        ]

    def _reasoning_close_frames(full_reasoning: str) -> list[str]:
        """reasoning 输出项收尾两帧：part.done（聚合全文）+ item.done（completed）。"""
        return [
            _frame({
                "type": "response.reasoning_summary_part.done",
                "item_id": reasoning_id,
                "output_index": reasoning_index,
                "summary_index": 0,
                "part": {"type": "summary_text", "text": full_reasoning},
            }),
            _frame({
                "type": "response.output_item.done",
                "output_index": reasoning_index,
                "item": _reasoning_item(reasoning_id, full_reasoning, "completed"),
            }),
        ]

    async for event in stream:
        if isinstance(event, MessageStart):
            model = event.resolved_model
            yield _frame({
                "type": "response.created",
                "response": _response_object(response_id, created_at, model, "in_progress"),
            })
            # 开启帧推迟到首个 ContentDelta（懒开启）：先想后答场景 reasoning 输出项先行
        elif isinstance(event, ReasoningDelta):
            reasoning_parts.append(event.text)
            if not reasoning_open:
                reasoning_open = True
                reasoning_index = next_index
                next_index += 1
                yield _frame({
                    "type": "response.output_item.added",
                    "output_index": reasoning_index,
                    "item": {"id": reasoning_id, "type": "reasoning", "status": "in_progress", "summary": []},
                })
                yield _frame({
                    "type": "response.reasoning_summary_part.added",
                    "item_id": reasoning_id,
                    "output_index": reasoning_index,
                    "summary_index": 0,
                    "part": {"type": "summary_text", "text": ""},
                })
            yield _frame({
                "type": "response.reasoning_summary_text.delta",
                "item_id": reasoning_id,
                "output_index": reasoning_index,
                "summary_index": 0,
                "delta": event.text,
            })
        elif isinstance(event, ContentDelta):
            if reasoning_open:
                reasoning_open = False
                for frame in _reasoning_close_frames("".join(reasoning_parts)):
                    yield frame  # 先想后答：思维链在正文前收尾
            if not message_open:
                message_open = True
                message_index = next_index
                next_index += 1
                for frame in _message_open_frames():
                    yield frame
            text_parts.append(event.text)
            yield _frame({
                "type": "response.output_text.delta",
                "item_id": item_id,
                "output_index": message_index,
                "content_index": 0,
                "delta": event.text,
            })
        elif isinstance(event, ToolCallDelta):
            yield _frame({
                "type": "response.function_call_arguments.delta",
                "item_id": event.id or "",
                "output_index": event.index,
                "delta": event.arguments_delta,
            })
        elif isinstance(event, UsageEvent):
            usage = event.usage  # 缓存：不发帧，并入 completed
        elif isinstance(event, Notice):
            # 通知编码为 SSE 注释行：标准 SDK 完全无感，自有调用方解析原始流做"正在重试"提示
            payload = json.dumps(
                {"type": "notice", "reason": event.reason, "attempt": event.attempt},
                ensure_ascii=False,
            )
            yield f": {payload}\n\n"
        elif isinstance(event, Done):
            if reasoning_open:
                reasoning_open = False
                for frame in _reasoning_close_frames("".join(reasoning_parts)):
                    yield frame  # 仅思维链无正文：reasoning 在 Done 处收尾
            if not message_open:
                message_open = True
                message_index = next_index
                next_index += 1
                for frame in _message_open_frames():
                    yield frame  # 懒开启同一逻辑：空 message item 开闭
            full_text = "".join(text_parts)
            yield _frame({
                "type": "response.output_text.done",
                "item_id": item_id,
                "output_index": message_index,
                "content_index": 0,
                "text": full_text,
            })
            yield _frame({
                "type": "response.content_part.done",
                "item_id": item_id,
                "output_index": message_index,
                "content_index": 0,
                "part": _text_part(full_text),
            })
            yield _frame({
                "type": "response.output_item.done",
                "output_index": message_index,
                "item": _message_item(item_id, full_text, "completed"),
            })
            output_items = [_message_item(item_id, full_text, "completed")]
            if reasoning_parts:
                # 思维链存在时 completed.output = [reasoning(全文), message]，先想后答
                output_items.insert(0, _reasoning_item(reasoning_id, "".join(reasoning_parts), "completed"))
            yield _frame({
                "type": "response.completed",
                "response": _response_object(
                    response_id, created_at, model, "completed",
                    output=output_items,
                    usage=usage,
                ),
            })
        elif isinstance(event, ErrorEvent):
            # 流式中途失败：failed 帧后终止，不重试不 fallback；detail/内部信息不外发
            yield _frame({
                "type": "response.failed",
                "response": _response_object(
                    response_id, created_at, model, "failed",
                    error={"code": event.code, "message": event.message},
                ),
            })
            return


async def to_sse(
    stream: AsyncIterator[StreamEvent],
    *,
    response_id: str = "resp-gw",
) -> AsyncIterator[str]:
    """事件流 → SSE 帧入口；兜底捕获首事件前逃出的事件流终态 DomainError（如重试耗尽），转 response.failed 帧后终止。"""
    try:
        async for frame in _encode_events(stream, response_id=response_id):
            yield frame
    except DomainError as err:
        # 与 ErrorEvent 分支同格式：failed 帧（error 只带稳定码与消息）
        yield f"data: {json.dumps({'type': 'response.failed', 'response': _response_object(response_id, int(time.time()), '', 'failed', error={'code': err.code.value, 'message': err.message})}, ensure_ascii=False)}\n\n"
