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

    type: Literal["text"]
    text: str


class ImageUrl(StrictModel):
    """图像 URL 及解析细节档位。"""

    url: str
    detail: Literal["auto", "low", "high"] = "auto"


class ImageUrlPart(StrictModel):
    """图像内容分片。"""

    type: Literal["image_url"]
    image_url: ImageUrl


class ToolCallFunction(StrictModel):
    """工具调用的函数名与参数（JSON 字符串）。"""

    name: str
    arguments: str


class ToolCall(StrictModel):
    """一次工具调用。"""

    id: str
    type: Literal["function"] = "function"
    function: ToolCallFunction


class ChatMessage(StrictModel):
    """对话消息。"""

    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[TextPart | ImageUrlPart] | None = None
    name: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None


class FunctionDefinition(StrictModel):
    """函数工具定义。"""

    name: str
    description: str | None = None
    parameters: dict | None = None
    strict: bool = False


class Tool(StrictModel):
    """工具包装。"""

    type: Literal["function"] = "function"
    function: FunctionDefinition


class JsonSchemaSpec(StrictModel):
    """JSON Schema 结构化输出规格。"""

    name: str
    schema_: dict = Field(alias="schema")
    strict: bool = False


class ResponseFormat(StrictModel):
    """响应格式要求。"""

    type: Literal["text", "json_object", "json_schema"]
    json_schema: JsonSchemaSpec | None = None


class StreamOptions(StrictModel):
    """流式选项。"""

    include_usage: bool = False


class PromptRef(StrictModel):
    """Prompt 模板引用：name + version（必须显式）+ 变量。"""

    name: str                                # 模板名
    version: str                             # 版本，必须显式指定，禁止 latest 隐式解析
    variables: dict = Field(default_factory=dict)   # 渲染变量


class ChatCompletionRequest(StrictModel):
    """Chat Completions 请求。model 为逻辑别名，实际端点由 Router 决定。"""

    model: str
    messages: list[ChatMessage] | None = None   # Messages API 模式必填；Prompt 模式必须为空
    prompt: PromptRef | None = None             # Prompt API 模式：模板引用
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, ge=0, le=1)
    max_tokens: int | None = Field(None, gt=0)            # 旧命名，兼容保留
    max_completion_tokens: int | None = Field(None, gt=0)
    stop: str | list[str] | None = None
    tools: list[Tool] | None = None
    tool_choice: Literal["auto", "none", "required"] | None = None
    parallel_tool_calls: bool | None = None
    response_format: ResponseFormat | None = None
    seed: int | None = None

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
