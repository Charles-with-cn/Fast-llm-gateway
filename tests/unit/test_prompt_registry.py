"""PromptRegistry 单元测试：注册、下划线跳过、不可变 hash、变量校验与未命中。"""
from __future__ import annotations

from pathlib import Path

import pytest

from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.prompts.manager import PromptRegistry

FIXTURE_PROMPTS = Path(__file__).parent.parent / "fixtures" / "prompts"

_BUNDLE_YAML = """name: demo
version: v1
templates:
  user: user.jinja2
input_schema:
  type: object
  properties:
    user_input: { type: string }
  required: [user_input]
"""


def _write_bundle(root: Path, name: str, version: str, template_text: str = "{{ user_input }}") -> Path:
    """在临时目录写入一个 Bundle（bundle.yaml + user.jinja2）。"""
    bundle_dir = root / name / version
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "bundle.yaml").write_text(
        _BUNDLE_YAML.replace("name: demo", f"name: {name.strip('_')}").replace("version: v1", f"version: {version}"),
        encoding="utf-8",
    )
    (bundle_dir / "user.jinja2").write_text(template_text, encoding="utf-8")
    return bundle_dir


def test_load_bundles():
    """验证 name+version 正确注册。"""
    registry = PromptRegistry.from_directory(FIXTURE_PROMPTS)
    listed = registry.list()
    keys = {(item["name"], item["version"]) for item in listed}
    assert ("basic", "v1") in keys
    assert ("structured", "v1") in keys
    assert all(item["content_hash"] for item in listed)


def test_underscore_dirs_skipped(tmp_path):
    """验证下划线目录不注册。"""
    bundle_dir = tmp_path / "_demo" / "v1"
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "bundle.yaml").write_text(
        "name: _demo\nversion: v1\ntemplates:\n  user: user.jinja2\n", encoding="utf-8"
    )
    (bundle_dir / "user.jinja2").write_text("hi", encoding="utf-8")
    registry = PromptRegistry.from_directory(tmp_path)
    assert registry.list() == []


def test_immutable_hash_reject(tmp_path):
    """验证同版不同 hash 拒绝加载（manifest 机制）。"""
    bundle_dir = _write_bundle(tmp_path, "demo", "v1")
    PromptRegistry.from_directory(tmp_path)  # 首次加载写入 manifest
    (bundle_dir / "user.jinja2").write_text("changed {{ user_input }}", encoding="utf-8")
    with pytest.raises(ValueError, match="内容已变更"):
        PromptRegistry.from_directory(tmp_path)


def test_variables_missing_rejected():
    """验证缺必填变量抛 prompt_variable_invalid。"""
    registry = PromptRegistry.from_directory(FIXTURE_PROMPTS)
    bundle = registry.get("basic", "v1")
    with pytest.raises(DomainError) as exc_info:
        registry.validate_variables(bundle, {})
    assert exc_info.value.code is ErrorCode.PROMPT_VARIABLE_INVALID


def test_variables_overlength_rejected():
    """验证超 maxLength 拒绝。"""
    registry = PromptRegistry.from_directory(FIXTURE_PROMPTS)
    bundle = registry.get("basic", "v1")
    with pytest.raises(DomainError) as exc_info:
        registry.validate_variables(bundle, {"user_input": "x" * 5000})
    assert exc_info.value.code is ErrorCode.PROMPT_VARIABLE_INVALID


def test_prompt_not_found():
    """验证未命中抛 prompt_not_found。"""
    registry = PromptRegistry.from_directory(FIXTURE_PROMPTS)
    with pytest.raises(DomainError) as exc_info:
        registry.get("no-such", "v9")
    assert exc_info.value.code is ErrorCode.PROMPT_NOT_FOUND
