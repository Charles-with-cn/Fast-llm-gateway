"""流式标准事件流：Adapter 输出与 Agent Loop 消费的唯一事件语言（streaming-first）。"""
from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from .messages import Usage


class StreamEvent(BaseModel):
    """事件基类，type 为判别字段。"""

    type: str


class MessageStart(StreamEvent):
    """消息开始事件：携带路由结果与连接层观测数据。"""

    type: Literal["message_start"] = "message_start"
    resolved_model: str                          # {provider}/{upstream_model}
    provider_request_id: str | None = None       # 上游响应头的供应商请求 ID（对账用）


class ContentDelta(StreamEvent):
    """文本增量。"""

    type: Literal["content_delta"] = "content_delta"
    text: str


class ReasoningDelta(StreamEvent):
    """模型思维链增量：与 ContentDelta（回答）平级分离，全程不与回答流混合。"""

    type: Literal["reasoning_delta"] = "reasoning_delta"
    text: str


class ToolCallDelta(StreamEvent):
    """工具调用增量，arguments 分片到达。"""

    type: Literal["tool_call_delta"] = "tool_call_delta"
    index: int
    id: str | None = None
    name: str | None = None
    arguments_delta: str = ""


class UsageEvent(StreamEvent):
    """token 用量事件（通常在末包）。"""

    type: Literal["usage"] = "usage"
    usage: Usage


class Done(StreamEvent):
    """正常结束事件。"""

    type: Literal["done"] = "done"
    finish_reason: str


class ErrorEvent(StreamEvent):
    """流式中途失败：发送本事件后终止流，不重试不 fallback。"""

    type: Literal["error"] = "error"
    code: str
    message: str
    layer: str


class TerminalState(StrEnum):
    """流式调用的唯一终态：三态互斥、原子迁移、不可中途切换。

    disconnect 不单独占终态——调用方断开归为 cancelled，终态只能由执行自身决定。
    """

    COMPLETED = "completed"    # 正常完整结束
    FAILED = "failed"          # 错误终止（L1~L4 任一校验失败）
    CANCELLED = "cancelled"    # 调用方断开或内部超时导致取消


class Notice(StreamEvent):
    """网关自治行为通知（如结构化修复重试）：对外编码为 SSE 注释行，标准 SDK 完全无感。"""

    type: Literal["notice"] = "notice"
    reason: str                 # 通知原因：如 schema_repair
    attempt: int = 0            # 当前修复尝试序号
