"""OpenAI Chat Completions 外部协议 Schema（纯外部，禁止 import domain）。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# OpenAI 有但本网关不支持的字段：L2 词汇校验时归类为"已知但不支持"
KNOWN_UNSUPPORTED_PARAMS = {
    "n", "logprobs", "top_logprobs", "logit_bias",
    "presence_penalty", "frequency_penalty",
    "service_tier", "reasoning_effort", "prediction",
    "audio", "modalities", "store", "metadata", "user",
}


class StrictModel(BaseModel):
    """基类：禁止任何未声明字段，确保不支持参数被明确拒绝而非透传。"""

    model_config = ConfigDict(extra="forbid")


class TextPart(StrictModel):
    """文本内容分片。"""

    type: Literal["text"] = Field(description="分片类型，固定为 text")
    text: str = Field(description="文本内容")


class ImageUrl(StrictModel):
    """图像 URL 及解析细节档位。"""

    url: str = Field(description="图像 URL（http(s) 或 data URI）")
    detail: Literal["auto", "low", "high"] = Field("auto", description="图像解析细节档位")


class ImageUrlPart(StrictModel):
    """图像内容分片。"""

    type: Literal["image_url"] = Field(description="分片类型，固定为 image_url")
    image_url: ImageUrl = Field(description="图像 URL 与解析细节")


class ToolCallFunction(StrictModel):
    """工具调用的函数名与参数（JSON 字符串）。"""

    name: str = Field(description="被调用函数名")
    arguments: str = Field(description="函数参数（JSON 字符串）")


class ToolCall(StrictModel):
    """一次工具调用。"""

    id: str = Field(description="工具调用标识")
    type: Literal["function"] = Field("function", description="调用类型，固定为 function")
    function: ToolCallFunction = Field(description="函数名与参数")


class ChatMessage(StrictModel):
    """对话消息。"""

    role: Literal["system", "user", "assistant", "tool"] = Field(description="消息角色")
    content: str | list[TextPart | ImageUrlPart] | None = Field(None, description="消息内容（纯文本或多模态分片数组）")
    name: str | None = Field(None, description="参与者名称（可选，用于区分同角色发言方）")
    tool_calls: list[ToolCall] | None = Field(None, description="assistant 消息发起的工具调用列表")
    tool_call_id: str | None = Field(None, description="tool 角色消息对应的工具调用标识")


class FunctionDefinition(StrictModel):
    """函数工具定义。"""

    name: str = Field(description="函数名")
    description: str | None = Field(None, description="函数功能说明（供模型决策调用）")
    parameters: dict | None = Field(None, description="参数 JSON Schema")
    strict: bool = Field(False, description="是否启用严格 Schema 模式")


class Tool(StrictModel):
    """工具包装。"""

    type: Literal["function"] = Field("function", description="工具类型，固定为 function")
    function: FunctionDefinition = Field(description="函数定义")


class JsonSchemaSpec(StrictModel):
    """JSON Schema 结构化输出规格。"""

    name: str = Field(description="Schema 名称")
    schema_: dict = Field(alias="schema", description="JSON Schema 定义")
    strict: bool = Field(False, description="是否启用严格 Schema 模式")


class ResponseFormat(StrictModel):
    """响应格式要求。"""

    type: Literal["text", "json_object", "json_schema"] = Field(description="输出格式类型")
    json_schema: JsonSchemaSpec | None = Field(None, description="json_schema 类型时的结构化输出规格")


class StreamOptions(StrictModel):
    """流式选项。"""

    include_usage: bool = Field(False, description="流式末 chunk 是否携带 token 用量")


class PromptRef(StrictModel):
    """Prompt 模板引用：name + version（必须显式）+ 变量。"""

    name: str = Field(description="模板名")
    version: str = Field(description="模板版本，必须显式指定，禁止 latest 隐式解析")
    variables: dict = Field(default_factory=dict, description="模板渲染变量")


class ChatCompletionRequest(StrictModel):
    """Chat Completions 请求。model 为逻辑别名，实际端点由 Router 决定。"""

    model: str = Field(min_length=1, description="逻辑模型别名（非上游模型名，实际端点由网关路由决定）")
    messages: list[ChatMessage] | None = Field(None, description="对话消息列表：Messages API 模式必填；Prompt 模式必须为空")
    prompt: PromptRef | None = Field(None, description="Prompt API 模式：模板引用（与 messages 二选一）")
    stream: bool = Field(False, description="是否流式输出（SSE）")
    stream_options: StreamOptions | None = Field(None, description="流式选项（仅 stream=true 时生效）")
    temperature: float | None = Field(None, ge=0, le=2, description="采样温度，越高越发散")
    top_p: float | None = Field(None, ge=0, le=1, description="核采样概率阈值")
    max_tokens: int | None = Field(None, gt=0, description="最大输出 token 数（旧命名，兼容保留）")
    max_completion_tokens: int | None = Field(None, gt=0, description="最大输出 token 数（新命名，优先）")
    stop: str | list[str] | None = Field(None, description="停止序列（命中即停止生成）")
    tools: list[Tool] | None = Field(None, description="可用工具列表")
    tool_choice: Literal["auto", "none", "required"] | None = Field(None, description="工具调用策略")
    parallel_tool_calls: bool | None = Field(None, description="是否允许并行工具调用")
    response_format: ResponseFormat | None = Field(None, description="响应格式要求（结构化输出）")
    seed: int | None = Field(None, description="随机种子（尽力复现）")

    @model_validator(mode="after")
    def _messages_xor_prompt(self) -> "ChatCompletionRequest":
        """二选一校验：messages 与 prompt 同时缺失为非法（同传的冲突由 normalizer 细分报错）。"""
        if not self.messages and not self.prompt:
            raise ValueError("messages 与 prompt 必须提供其一")
        return self


# ---------- 非流式响应（model 字段 = resolved_model） ----------

class PromptTokensDetails(StrictModel):
    """输入 token 细目：缓存命中量。"""

    cached_tokens: int = 0


class CompletionTokensDetails(StrictModel):
    """输出 token 细目：推理思维链用量。"""

    reasoning_tokens: int = 0


class UsageInfo(StrictModel):
    """token 用量。"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    prompt_tokens_details: PromptTokensDetails | None = None
    completion_tokens_details: CompletionTokensDetails | None = None


class ChoiceMessage(StrictModel):
    """响应中的 assistant 消息。"""

    role: Literal["assistant"] = "assistant"
    content: str | None = None
    reasoning_content: str | None = Field(default=None, description="推理模型思维链增量（OpenAI 兼容扩展，标准 SDK 无感忽略）")
    tool_calls: list[ToolCall] | None = None


class Choice(StrictModel):
    """非流式 choice（本网关仅支持单 choice）。"""

    index: int = 0
    message: ChoiceMessage
    finish_reason: str | None = None


class ChatCompletionResponse(StrictModel):
    """非流式响应。model = resolved_model（{provider}/{upstream_model}）。"""

    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[Choice]
    usage: UsageInfo | None = None


# ---------- 流式 chunk ----------

class DeltaChoice(StrictModel):
    """流式增量 choice。"""

    index: int = 0
    delta: ChoiceMessage
    finish_reason: str | None = None


class ChatCompletionChunk(StrictModel):
    """流式 chunk，model 字段与非流式一致，全程为 resolved_model。"""

    id: str
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int
    model: str
    choices: list[DeltaChoice]
    usage: UsageInfo | None = None  # 仅末 chunk（stream_options.include_usage 时）
