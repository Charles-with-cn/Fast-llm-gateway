"""模板渲染单元测试：StrictUndefined、沙箱隔离与正常渲染。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.prompts.bundle import BundleMeta
from fast_llm_gateway.prompts.manager import PromptBundle
from fast_llm_gateway.prompts.renderer import render_messages


def _bundle(templates: dict[str, str]) -> PromptBundle:
    """构造内存 Bundle（templates 角色即文件名占位）。"""
    meta = BundleMeta(
        name="t",
        version="v1",
        templates={role: f"{role}.jinja2" for role in templates},
    )
    return PromptBundle(meta=meta, templates=templates, content_hash="h")


def test_strict_undefined_fails():
    """验证缺失变量渲染立即失败。"""
    bundle = _bundle({"user": "{{ missing_var }}"})
    with pytest.raises(DomainError) as exc_info:
        render_messages(bundle, {})
    assert exc_info.value.code is ErrorCode.PROMPT_VARIABLE_INVALID


def test_sandbox_blocks_attribute_access():
    """验证属性穿越被沙箱禁止。"""
    bundle = _bundle({"user": "{{ ''.__class__.__mro__ }}"})
    with pytest.raises(DomainError) as exc_info:
        render_messages(bundle, {})
    assert exc_info.value.code is ErrorCode.PROMPT_VARIABLE_INVALID


def test_variable_and_condition_render():
    """验证变量替换与条件分支正常渲染。"""
    bundle = _bundle({
        "system": "你是助手。{% if vip %}VIP 模式{% endif %}",
        "user": "{{ name }} 的问题",
    })
    messages = render_messages(bundle, {"name": "小明", "vip": True})
    assert [m.role.value for m in messages] == ["system", "user"]
    assert messages[0].content == "你是助手。VIP 模式"
    assert messages[1].content == "小明 的问题"
