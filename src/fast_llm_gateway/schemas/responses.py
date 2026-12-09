"""OpenAI Responses 外部协议 Schema（纯外部，禁止 import domain）。

仅覆盖网关声明支持的字段集；不做编译式兼容，
仅当 Provider 原生支持 Responses 形态时才会被路由调用。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .openai import ChatMessage, StrictModel, Tool

# OpenAI Responses 有但本网关不支持的字段（L2 词汇校验归类用）
KNOWN_UNSUPPORTED_RESPONSES_PARAMS = {
    "previous_response_id", "store", "background", "include",
    "metadata", "truncation", "service_tier", "reasoning",
}


class TextFormat(StrictModel):
    """Responses text.format：扁平结构（name/schema 直接挂在 format 下，区别于 chat 的嵌套 json_schema）。"""

    type: Literal["text", "json_object", "json_schema"] = "text"
    name: str | None = Field(None, max_length=64, description="Schema 名称（json_schema 时必填）")
    schema_: dict | None = Field(None, alias="schema", description="JSON Schema 对象（json_schema 时必填）")
    description: str | None = None
    strict: bool | None = None

    @model_validator(mode="after")
    def _require_schema_fields(self) -> TextFormat:
        """json_schema 档必须携带 name 与 schema（OpenAI 官方语义）。"""
        if self.type == "json_schema" and (not self.name or not self.schema_):
            raise ValueError("json_schema 档 name 与 schema 必填")
        return self


class TextConfig(StrictModel):
    """text 配置对象（verbosity 等不支持字段由 extra=forbid 拒绝）。"""

    format: TextFormat


class ResponsesApiRequest(StrictModel):
    """Responses 请求。model 为逻辑别名。"""

    model: str = Field(min_length=1, description="逻辑模型别名（非上游模型名，实际端点由网关路由决定）")
    input: str | list[ChatMessage] = Field(description="输入：纯文本或消息列表")
    instructions: str | None = Field(None, description="系统级指令（最高优先级行为约束）")
    stream: bool = Field(False, description="是否流式输出（SSE）")
    max_output_tokens: int | None = Field(None, gt=0, description="最大输出 token 数")
    temperature: float | None = Field(None, ge=0, le=2, description="采样温度，越高越发散")
    top_p: float | None = Field(None, ge=0, le=1, description="核采样概率阈值")
    tools: list[Tool] | None = Field(None, description="可用工具列表")
    tool_choice: Literal["auto", "none", "required"] | None = Field(None, description="工具调用策略")
    text: TextConfig | None = Field(None, description="输出文本配置（format 结构化约束）")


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
