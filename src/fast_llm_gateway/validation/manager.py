"""业务规则集管理：两级目录加载、不可变校验、进程内缓存。

目录结构（与 prompts/ 同构）：
    {root}/{name}/{version}/rules.yaml
    {root}/_前缀目录/          # 跳过（示例/实验）

rules.yaml 的 name/version 必须与目录名一致；同版内容变更经 .manifest.json 拒绝启动；
规则类型与 business_rule 操作符合法性在加载期校验（fail-fast）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

from ..domain.errors import DomainError, ErrorCode

logger = logging.getLogger(__name__)

# 已注册的规则类型（与 rules.CHECKS 保持一致；manager 不导入执行器以避免循环依赖）
_RULE_TYPES = frozenset({"regex", "enum", "closed_enum", "business_rule"})
# business_rule 声明式操作符白名单
_BUSINESS_OPS = frozenset({"range", "compare", "cross_field"})
# 比较操作符白名单
_COMPARE_OPS = frozenset({"gte", "lte", "gt", "lt", "eq", "ne"})


class RuleCfg(BaseModel):
    """单条业务规则（rules.yaml rules 列表元素）。"""

    model_config = ConfigDict(extra="forbid")

    id: str  # 规则标识（集内唯一）
    type: Literal["regex", "enum", "closed_enum", "business_rule"]  # 规则类型
    path: str | None = None  # 取值路径（点分）；None 表示全文即值
    params: dict[str, Any] = {}  # 类型相关参数（pattern/values/range/compare/cross_field）
    on_fail: Literal["audit_only", "truncate"] = "audit_only"  # 违规动作：仅审计 / 截断拒绝

    @model_validator(mode="after")
    def _validate_operator(self) -> RuleCfg:
        """加载期校验 business_rule 操作符合法性（fail-fast）。"""
        if self.type != "business_rule":
            return self
        ops = _BUSINESS_OPS & set(self.params)
        if len(ops) != 1:
            raise ValueError(
                f"规则 '{self.id}' 的 business_rule 必须恰好声明一种操作符（range/compare/cross_field）"
            )
        op = next(iter(ops))
        body = self.params[op]
        if not isinstance(body, dict):
            raise ValueError(f"规则 '{self.id}' 的操作符 '{op}' 参数必须是映射")
        if op == "range":
            if "min" not in body or "max" not in body:
                raise ValueError(f"规则 '{self.id}' 的 range 操作符缺少 min/max")
        else:
            cmp_op = body.get("op")
            if cmp_op not in _COMPARE_OPS:
                raise ValueError(f"规则 '{self.id}' 存在未知比较操作符: {cmp_op!r}")
            if op == "compare" and "value" not in body:
                raise ValueError(f"规则 '{self.id}' 的 compare 操作符缺少 value")
            if op == "cross_field" and not body.get("right"):
                raise ValueError(f"规则 '{self.id}' 的 cross_field 操作符缺少 right")
        return self


class _RulesetFile(BaseModel):
    """rules.yaml 顶层结构。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str
    rules: list[RuleCfg]


@dataclass
class RuleSet:
    """已加载的规则集：元数据 + 规则列表 + 内容哈希。"""

    name: str  # 规则集名称（目录名）
    version: str  # 规则集版本（目录名）
    rules: list[RuleCfg]  # 规则列表
    content_hash: str  # sha256 前 16 位


def _hash_files(directory: Path) -> str:
    """规则集内容哈希：目录内文件（路径+内容）规范化后取 sha256 前 16 位。"""
    h = hashlib.sha256()
    for file in sorted(directory.rglob("*")):
        if file.is_file() and file.name != ".manifest.json":
            h.update(file.relative_to(directory).as_posix().encode())
            h.update(file.read_bytes())
    return h.hexdigest()[:16]


class RulesetRegistry:
    """规则集注册表：name+version → RuleSet，启动加载、进程内不可变。"""

    def __init__(self, rulesets: dict[tuple[str, str], RuleSet]):
        self._rulesets = dict(rulesets)

    @classmethod
    def from_directory(cls, path: str | Path) -> RulesetRegistry:
        """扫描 {root}/{name}/{version}/ 加载全部规则集；目录不存在返回空注册表。"""
        root = Path(path)
        if not root.is_dir():
            return cls({})
        rulesets: dict[tuple[str, str], RuleSet] = {}
        for ruleset_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            if ruleset_dir.name.startswith("_"):  # 下划线前缀：示例/实验目录，跳过
                continue
            for version_dir in sorted(p for p in ruleset_dir.iterdir() if p.is_dir()):
                if version_dir.name.startswith("_"):
                    continue
                ruleset = _load_ruleset(version_dir, ruleset_dir.name, version_dir.name)
                key = (ruleset.name, ruleset.version)
                if key in rulesets:
                    raise ValueError(f"规则集重复注册: {key[0]}@{key[1]}")
                rulesets[key] = ruleset
                logger.info("注册业务规则集 %s@%s (hash=%s)", *key, ruleset.content_hash)
        return cls(rulesets)

    def get(self, name: str, version: str) -> RuleSet:
        """按名称与版本取规则集，未命中抛 PROMPT_NOT_FOUND。"""
        key = (name, version)
        if key not in self._rulesets:
            raise DomainError(
                ErrorCode.PROMPT_NOT_FOUND,
                f"Ruleset '{name}@{version}' not found.",
                detail={"name": name, "version": version},
            )
        return self._rulesets[key]

    def hashes(self) -> dict[str, str]:
        """全部规则集的哈希表（"name@version" → content_hash）：用于决策版本冻结。"""
        return {f"{n}@{v}": rs.content_hash for (n, v), rs in self._rulesets.items()}


def _load_ruleset(directory: Path, name: str, version: str) -> RuleSet:
    """加载单个规则集：内容哈希 → 不可变比对 → 解析校验 → 写 manifest。"""
    content_hash = _hash_files(directory)
    manifest_file = directory / ".manifest.json"
    if manifest_file.exists():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        if manifest.get("content_hash") != content_hash:
            raise ValueError(
                f"规则集 {name}@{version} 内容已变更（hash {manifest.get('content_hash')} → "
                f"{content_hash}）：已发布版本不可变，请新增版本目录"
            )
    else:
        manifest_file.write_text(
            json.dumps(
                {"name": name, "version": version, "content_hash": content_hash},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    rules_file = directory / "rules.yaml"
    if not rules_file.exists():
        raise ValueError(f"规则集 {name}@{version} 缺少 rules.yaml")
    meta = _RulesetFile.model_validate(yaml.safe_load(rules_file.read_text(encoding="utf-8")))
    if meta.name != name or meta.version != version:
        raise ValueError(
            f"rules.yaml 声明的 {meta.name}@{meta.version} 与目录名 {name}@{version} 不一致"
        )
    ids = [r.id for r in meta.rules]
    if len(ids) != len(set(ids)):
        raise ValueError(f"规则集 {name}@{version} 存在重复规则 id")
    for rule in meta.rules:
        if rule.type not in _RULE_TYPES:
            raise ValueError(f"规则 '{rule.id}' 存在未知规则类型: {rule.type!r}")
    return RuleSet(name=name, version=version, rules=meta.rules, content_hash=content_hash)
