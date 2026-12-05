"""规则集注册表测试：加载注册、目录一致性、重复拒绝、下划线跳过、hash 不可变、操作符 fail-fast。"""
from __future__ import annotations

from pathlib import Path

import pytest

from fast_llm_gateway.validation import manager
from fast_llm_gateway.validation.manager import RuleSet, RulesetRegistry


def _write_ruleset(root: Path, name: str, version: str, yaml_text: str) -> Path:
    """在临时目录写入一个规则集（rules.yaml）。"""
    directory = root / name / version
    directory.mkdir(parents=True)
    (directory / "rules.yaml").write_text(yaml_text, encoding="utf-8")
    return directory


_VALID_YAML = """
name: ticket
version: v1
rules:
  - id: r1
    type: regex
    params: { pattern: '\d+' }
"""


def test_load_and_register(tmp_path):
    """验证两级目录加载注册：get 命中且 content_hash 为 16 位。"""
    _write_ruleset(tmp_path, "ticket", "v1", _VALID_YAML)
    registry = RulesetRegistry.from_directory(tmp_path)
    ruleset = registry.get("ticket", "v1")
    assert ruleset.name == "ticket" and ruleset.version == "v1"
    assert len(ruleset.content_hash) == 16
    assert registry.hashes() == {"ticket@v1": ruleset.content_hash}


def test_dir_name_mismatch_rejected(tmp_path):
    """验证 rules.yaml 的 name/version 与目录名不一致时拒绝加载。"""
    bad = _VALID_YAML.replace("name: ticket", "name: other")
    _write_ruleset(tmp_path, "ticket", "v1", bad)
    with pytest.raises(ValueError, match="不一致"):
        RulesetRegistry.from_directory(tmp_path)


def test_duplicate_registration_rejected(tmp_path, monkeypatch):
    """验证重复注册（name+version 相同）被拒绝。"""
    (tmp_path / "a" / "v1").mkdir(parents=True)
    (tmp_path / "b" / "v1").mkdir(parents=True)
    forged = RuleSet(name="dup", version="v1", rules=[], content_hash="x" * 16)
    monkeypatch.setattr(manager, "_load_ruleset", lambda *args: forged)
    with pytest.raises(ValueError, match="重复注册"):
        RulesetRegistry.from_directory(tmp_path)


def test_underscore_dirs_skipped(tmp_path):
    """验证下划线前缀目录被跳过（示例/实验不注册）。"""
    _write_ruleset(tmp_path, "_demo", "v1", _VALID_YAML.replace("name: ticket", "name: _demo"))
    registry = RulesetRegistry.from_directory(tmp_path)
    assert registry.hashes() == {}


def test_immutable_hash_rejected(tmp_path):
    """验证同版内容变更（hash 变化）经 manifest 比对拒绝启动。"""
    directory = _write_ruleset(tmp_path, "ticket", "v1", _VALID_YAML)
    RulesetRegistry.from_directory(tmp_path)  # 首次加载写入 manifest
    (directory / "rules.yaml").write_text(_VALID_YAML + "\n# changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不可变"):
        RulesetRegistry.from_directory(tmp_path)


def test_unknown_operator_rejected_at_load(tmp_path):
    """验证未知 business_rule 比较操作符在加载期拒绝（fail-fast）。"""
    bad = """
name: ticket
version: v1
rules:
  - id: bad
    type: business_rule
    path: score
    params: { compare: { op: between, value: 1 } }
"""
    _write_ruleset(tmp_path, "ticket", "v1", bad)
    with pytest.raises(ValueError, match="未知比较操作符"):
        RulesetRegistry.from_directory(tmp_path)


def test_missing_directory_returns_empty(tmp_path):
    """验证规则根目录不存在时返回空注册表。"""
    registry = RulesetRegistry.from_directory(tmp_path / "nonexistent")
    assert registry.hashes() == {}
