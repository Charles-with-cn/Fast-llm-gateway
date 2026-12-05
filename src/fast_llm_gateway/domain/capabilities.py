"""Provider 能力矩阵：请求规范化时对照检查，能力缺口一律拒绝。"""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class ApiShape(StrEnum):
    """Provider 原生支持的 API 协议形态，是路由的硬过滤条件。"""

    CHAT_COMPLETIONS = "chat_completions"
    RESPONSES = "responses"


class TokenParam(StrEnum):
    """供应商侧 max tokens 参数命名风格，Adapter 按此映射统一字段 max_output_tokens。"""

    MAX_TOKENS = "max_tokens"
    MAX_COMPLETION_TOKENS = "max_completion_tokens"
    MAX_OUTPUT_TOKENS = "max_output_tokens"


class JsonSchemaSupport(StrEnum):
    """Structured Output 支持级别。"""

    NATIVE = "native"            # 原生 JSON Schema
    JSON_OBJECT = "json_object"  # 仅 JSON Object 模式
    NONE = "none"                # 不支持结构化输出


class SystemMessageSupport(StrEnum):
    """system message 语义差异支持方式。"""

    SUPPORTED = "supported"
    MAPPED_TO_USER = "mapped_to_user"
    UNSUPPORTED = "unsupported"


class Capabilities(BaseModel):
    """Provider 能力矩阵，来自 config.yaml；规范化结果 × 能力矩阵 = 确定性翻译。"""

    api_shapes: list[ApiShape]
    streaming: bool = True  # 是否支持流式输出；False 时 Adapter 走非流式请求并合成事件序列（TTFT≈总延迟）
    token_param: TokenParam = TokenParam.MAX_TOKENS
    json_schema: JsonSchemaSupport = JsonSchemaSupport.NONE
    tools: bool = False
    parallel_tools: bool = False
    vision: bool = False
    system_message: SystemMessageSupport = SystemMessageSupport.SUPPORTED
    reasoning: bool = False
    context_window: int | None = None
