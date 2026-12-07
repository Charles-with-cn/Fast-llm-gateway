"""Model Adapter 协议：Agent Loop 唯一依赖，切换供应商只改 Adapter 实现。

约束：providers/ 以外的代码禁止 import 任何 OpenAI 响应结构
（不读 choices[0]、不识别供应商 chunk 类型）。
"""
from __future__ import annotations

from typing import AsyncIterator, Protocol

from ..domain.capabilities import Capabilities
from ..domain.events import (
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
from ..domain.messages import AssistantResult, ChatRequest, Message, ResponsesRequest, Role, Usage


class ModelAdapter(Protocol):
    """Adapter 协议（streaming-first）：非流式是事件流的聚合形态。

    api_shapes 仅含 chat_completions 的 Provider 不实现 responses_stream；
    Router 已在能力过滤阶段拒绝不支持的形态，不会调用到缺失的方法。
    """

    name: str
    capabilities: Capabilities

    def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Chat 形态流式调用，所有 Adapter 必须实现。"""
        ...

    def responses_stream(self, req: ResponsesRequest) -> AsyncIterator[StreamEvent]:
        """Responses 形态流式调用，仅原生支持的 Provider 实现。"""
        ...


async def collect(stream: AsyncIterator[StreamEvent]) -> AssistantResult:
    """将事件流聚合为非流式结果（非流式 = 事件流的聚合形态）。

    遇到 ErrorEvent 时以聚合中断形式抛出其内容（由上层转为 DomainError）。
    """
    text_parts: list[str] = []
    tool_calls: dict[int, dict] = {}
    finish_reason = "stop"
    usage: Usage | None = None
    resolved_model = ""

    async for event in stream:
        if isinstance(event, MessageStart):
            resolved_model = event.resolved_model
        elif isinstance(event, ContentDelta):
            text_parts.append(event.text)
        elif isinstance(event, ReasoningDelta):
            pass  # 思维链不入聚合结果：非流式不外发思考，回答与思维链全程分离
        elif isinstance(event, Notice):
            if event.reason == "output_normalized":
                text_parts.clear()  # 交付规范化：丢弃此前累积，后续 delta 为规范 JSON（Notice 契约）
        elif isinstance(event, ToolCallDelta):
            slot = tool_calls.setdefault(event.index, {"id": None, "name": None, "args": []})
            if event.id:
                slot["id"] = event.id
            if event.name:
                slot["name"] = event.name
            slot["args"].append(event.arguments_delta)
        elif isinstance(event, UsageEvent):
            usage = event.usage
        elif isinstance(event, Done):
            finish_reason = event.finish_reason
        elif isinstance(event, ErrorEvent):
            from ..domain.errors import DomainError, ErrorCode, Layer

            raise DomainError(
                ErrorCode(event.code),
                event.message,
                layer=Layer(event.layer),
            )

    from ..domain.messages import ToolCall

    message = Message(
        role=Role.ASSISTANT,
        content="".join(text_parts) or None,
        tool_calls=[
            ToolCall(id=slot["id"] or "", name=slot["name"] or "", arguments="".join(slot["args"]))
            for _, slot in sorted(tool_calls.items())
        ] or None,
    )
    return AssistantResult(
        message=message,
        finish_reason=finish_reason,  # type: ignore[arg-type]
        usage=usage,
        resolved_model=resolved_model,
    )
