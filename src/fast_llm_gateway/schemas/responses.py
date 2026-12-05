"""OpenAI Responses 外部协议 Schema（纯外部，禁止 import domain）。

仅覆盖网关声明支持的字段集；不做编译式兼容，
仅当 Provider 原生支持 Responses 形态时才会被路由调用。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .openai import ChatMessage, StrictModel, Tool

# OpenAI Responses 有但本网关不支持的字段（L2 词汇校验归类用）
KNOWN_UNSUPPORTED_RESPONSES_PARAMS = {
    "previous_response_id", "store", "background", "include",
    "metadata", "truncation", "service_tier", "reasoning",
}


class ResponsesApiRequest(StrictModel):
    """Responses 请求。model 为逻辑别名。"""

    model: str
    input: str | list[ChatMessage]          # 纯文本输入或消息列表
    instructions: str | None = None         # 系统级指令
    stream: bool = False
    max_output_tokens: int | None = Field(None, gt=0)
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, ge=0, le=1)
    tools: list[Tool] | None = None
    tool_choice: Literal["auto", "none", "required"] | None = None


class ResponsesUsageDetails(BaseModel):
    """Responses usage 细目：cached/reasoning 分解。"""

    cached_tokens: int | None = None       # 输入缓存命中 token 数
    reasoning_tokens: int | None = None    # 推理思维链 token 数


class ResponsesUsage(BaseModel):
    """Responses usage 对象（OpenAI Responses 协议）。"""

    input_tokens: int
    input_tokens_details: ResponsesUsageDetails | None = None
    output_tokens: int
    output_tokens_details: ResponsesUsageDetails | None = None
    total_tokens: int


class ResponsesApiResponse(BaseModel):
    """Responses 非流式响应：完整 response 对象（output 数组 + usage 细目 + status）。"""

    id: str
    object: str = "realtime.response"   # OpenAI Responses 协议对象标识
    created_at: int
    status: str                          # completed / failed / in_progress
    model: str                           # resolved_model
    output: list[dict[str, Any]] = []    # 输出项数组（message / function_call）
    usage: ResponsesUsage | None = None
    error: dict[str, Any] | None = None
