"""内部领域模型：Chat 与 Responses 双形态各自建模，共享消息/工具/用量基础构件。"""
from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field


class Role(StrEnum):
    """消息角色。"""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


# ---------- 共享基础构件 ----------

class TextContent(BaseModel):
    """文本内容块。"""

    type: Literal["text"] = "text"
    text: str


class ImageContent(BaseModel):
    """图像内容块（vision 能力相关）。"""

    type: Literal["image"] = "image"
    image_url: str
    detail: Literal["auto", "low", "high"] = "auto"


Content = Annotated[TextContent | ImageContent, Field(discriminator="type")]


class ToolCall(BaseModel):
    """一次工具调用；arguments 保留原始 JSON 字符串，由 L4 语义校验负责解析。"""

    id: str
    name: str
    arguments: str


class Message(BaseModel):
    """内部统一消息结构。"""

    role: Role
    content: str | list[Content] | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    name: str | None = None


class ToolDefinition(BaseModel):
    """工具定义，parameters 为 JSON Schema。"""

    name: str
    description: str | None = None
    parameters: dict
    strict: bool = False


class ResponseFormat(BaseModel):
    """结构化输出要求；json_schema 仅在能力矩阵为 native 时可达。"""

    type: Literal["text", "json_object", "json_schema"] = "text"
    json_schema: dict | None = None


class Usage(BaseModel):
    """token 用量统计。"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int = 0      # 命中缓存的输入 token（单独计价）
    reasoning_tokens: int = 0   # 推理模型思维链 token


# ---------- Chat Completions 形态 ----------

class ChatRequest(BaseModel):
    """Chat 形态内部统一请求。max_output_tokens 为统一命名，
    Adapter 按 capabilities.token_param 映射为供应商参数名。"""

    request_id: str                 # 网关生成的请求 ID，贯穿审计与错误响应
    requested_model: str            # 客户端请求的逻辑模型别名（如 agent-fast）
    messages: list[Message]         # 对话消息列表
    stream: bool = False            # 是否流式输出（SSE）
    temperature: float | None = None        # 采样温度，0~2，越高越发散
    top_p: float | None = None              # 核采样概率阈值，0~1
    max_output_tokens: int | None = None    # 最大输出 token 数（统一命名，Adapter 负责映射）
    stop: list[str] | None = None           # 停止序列：生成遇到任一序列即停止
    tools: list[ToolDefinition] | None = None       # 可用工具列表
    tool_choice: Literal["auto", "none", "required"] | None = None  # 工具选择策略
    parallel_tool_calls: bool | None = None         # 是否允许并行工具调用
    response_format: ResponseFormat | None = None   # 结构化输出要求
    seed: int | None = None                 # 随机种子：相同种子尽量复现输出（尽力而为）


# ---------- Responses 形态 ----------

class ResponsesRequest(BaseModel):
    """Responses 形态内部请求。仅路由到原生支持 Responses 的 Provider，不做编译式兼容。"""

    request_id: str                 # 网关生成的请求 ID
    requested_model: str            # 逻辑模型别名
    input: str | list[Message]      # 输入：纯文本或结构化消息列表
    instructions: str | None = None  # 系统级指令（等价于 system message）
    stream: bool = False            # 是否流式输出
    max_output_tokens: int | None = None    # 最大输出 token 数
    temperature: float | None = None        # 采样温度
    top_p: float | None = None              # 核采样概率阈值
    tools: list[ToolDefinition] | None = None       # 可用工具列表
    tool_choice: Literal["auto", "none", "required"] | None = None  # 工具选择策略
    text_format: ResponseFormat | None = None  # 结构化输出要求（text.format 翻译为共享领域结构）


# ---------- 聚合结果 ----------

class AssistantResult(BaseModel):
    """非流式结果（流式事件流的聚合形态）。"""

    message: Message                # assistant 消息
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter"]
    usage: Usage | None = None      # token 用量（部分供应商流式末包才返回）
    resolved_model: str             # 实际命中模型，规范格式 {provider}/{upstream_model}
