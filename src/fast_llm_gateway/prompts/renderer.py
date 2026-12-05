"""严格模板渲染：Jinja2 沙箱 + StrictUndefined，缺失变量在调用模型前失败。"""
from __future__ import annotations

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

from ..domain.errors import DomainError, ErrorCode, Layer
from ..domain.messages import Message, Role
from .manager import PromptBundle

# 沙箱环境：禁任意 Python 表达式、禁属性穿越；仅变量替换与条件分支；不注册自定义 filter
_ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)


def render_messages(bundle: PromptBundle, variables: dict) -> list[Message]:
    """渲染 Bundle 为完整消息列表：按 templates 声明顺序渲染，Few-shot 随后。

    渲染失败（StrictUndefined 等）翻译为 prompt_variable_invalid，不进入上游请求。
    """
    messages: list[Message] = []
    try:
        for role, text in bundle.templates.items():
            messages.append(Message(role=Role(role), content=_ENV.from_string(text).render(**variables)))
        for shot in bundle.meta.few_shot:
            messages.append(Message(role=Role(shot.role), content=_ENV.from_string(shot.content).render(**variables)))
    except (TemplateError, ValueError) as exc:
        raise DomainError(
            ErrorCode.PROMPT_VARIABLE_INVALID,
            f"Render failed for prompt '{bundle.meta.name}@{bundle.meta.version}': {exc}",
            layer=Layer.REQUEST,
        ) from exc
    return messages
