"""Prompt Bundle 元数据模型：bundle.yaml 的结构定义。

Prompt 是行为契约而非字符串：模板、输入/输出 Schema、Few-shot、工具契约、
Context 预算与 Eval 引用绑定为一个不可变单元。
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class BundleBase(BaseModel):
    """Bundle 配置基类：禁止未知字段，写错键名立即暴露。"""

    model_config = ConfigDict(extra="forbid")


class FewShotMessage(BundleBase):
    """Few-shot 示例消息，content 可含模板变量。"""

    role: str                       # 角色：system / user / assistant / tool
    content: str                    # 内容，支持 Jinja2 变量


class ToolContract(BundleBase):
    """工具契约：只绑定名称与参数 Schema，工具实现版本归 Harness 管理。"""

    name: str                                    # 工具名称
    description: str | None = None
    parameters: dict = Field(default_factory=dict)   # 参数 JSON Schema
    strict: bool = False                         # 是否严格模式（供应商原生支持时生效）


class OutputSchema(BundleBase):
    """输出 Schema：驱动 response_format，交付 L4 本地校验（两层保证）。"""

    name: str
    schema_: dict = Field(alias="schema")        # 输出 JSON Schema
    strict: bool = False


class BundleMeta(BundleBase):
    """bundle.yaml 元数据：一个 Prompt 版本的完整行为契约。"""

    name: str                                    # 模板名（注册表一级键）
    version: str                                 # 版本（注册表二级键），请求必须显式指定
    description: str = ""
    templates: dict[str, str]                    # 消息角色 → 模板文件名，如 {"system": "system.jinja2"}
    input_schema: dict = Field(default_factory=dict)     # 变量 JSON Schema（渲染前校验）
    output_schema: OutputSchema | None = None            # 输出 Schema，None 表示自由文本
    few_shot: list[FewShotMessage] = []                  # Few-shot 示例（可含变量）
    tools: list[ToolContract] = []                       # 工具契约列表
    default_model: str | None = None                     # 参考元数据：建议模型别名，仅记录 Trace 不强制
    max_context_tokens: int | None = None                # Context 预算，None 表示不检查
    eval_set: str | None = None                          # Eval 集引用（name@version），仅供外部工具消费
