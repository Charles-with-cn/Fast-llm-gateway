"""Prompt Registry：按 name+version 提供 Bundle，负责加载、hash 与变量校验。

文件是唯一真相源；启动加载、重启生效；同版不同 hash 拒绝启动（不可变规则）。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..domain.errors import DomainError, ErrorCode, Layer
from .bundle import BundleMeta

_MANIFEST = ".manifest.json"  # hash 清单文件：不可变校验的比对基线


@dataclass
class PromptBundle:
    """已加载的 Prompt Bundle：元数据 + 模板文本 + 内容哈希。"""

    meta: BundleMeta
    templates: dict[str, str]   # 模板角色 → 模板文本
    content_hash: str           # Bundle 整体规范化哈希（sha256 前 16 位）


class PromptRegistry:
    """模板注册表：name+version → PromptBundle，启动加载、进程内不可变。"""

    def __init__(self, bundles: dict[tuple[str, str], PromptBundle]) -> None:
        """以预加载的 Bundle 映射初始化注册表。"""
        self._bundles = bundles

    @classmethod
    def from_directory(cls, path: str | Path) -> PromptRegistry:
        """从目录加载全部 Bundle：{root}/{name}/{version}/ 两级结构，并做不可变校验。"""
        root = Path(path)
        if not root.exists():
            return cls({})  # 目录不存在：空注册表，允许不带 Prompt 功能的部署
        bundles: dict[tuple[str, str], PromptBundle] = {}
        hashes: dict[str, str] = {}
        for bundle_dir in sorted(root.glob("*/*/")):
            # 下划线开头为示例/测试目录，不注册
            if bundle_dir.name.startswith("_") or bundle_dir.parent.name.startswith("_"):
                continue
            bundle = _load_bundle(bundle_dir)
            key = (bundle.meta.name, bundle.meta.version)
            if key in bundles:
                raise ValueError(f"Prompt '{key[0]}@{key[1]}' 重复注册")
            bundles[key] = bundle
            hashes[f"{key[0]}@{key[1]}"] = bundle.content_hash
        _check_immutability(root, hashes)
        return cls(bundles)

    def get(self, name: str, version: str) -> PromptBundle:
        """按 name+version 取 Bundle，未命中抛 prompt_not_found。"""
        bundle = self._bundles.get((name, version))
        if bundle is None:
            raise DomainError(
                ErrorCode.PROMPT_NOT_FOUND,
                f"Prompt '{name}@{version}' not found in registry.",
                layer=Layer.REQUEST,
            )
        return bundle

    def list(self) -> list[dict]:
        """供 /admin/prompts 查询：列出全部注册条目的 name/version/content_hash。"""
        return [
            {"name": name, "version": version, "content_hash": bundle.content_hash}
            for (name, version), bundle in sorted(self._bundles.items())
        ]

    def validate_variables(self, bundle: PromptBundle, variables: dict) -> None:
        """按 input_schema 校验渲染变量，失败抛 prompt_variable_invalid。"""
        if not bundle.meta.input_schema:
            return  # 未声明输入 Schema：不做变量校验
        import jsonschema  # 延迟 import：未使用 Prompt 功能的部署不强制该依赖

        try:
            jsonschema.validate(variables, bundle.meta.input_schema)
        except jsonschema.ValidationError as exc:
            raise DomainError(
                ErrorCode.PROMPT_VARIABLE_INVALID,
                f"Invalid variables for prompt '{bundle.meta.name}@{bundle.meta.version}': {exc.message}",
                layer=Layer.REQUEST,
            ) from exc


def _load_bundle(bundle_dir: Path) -> PromptBundle:
    """加载单个 Bundle 目录：bundle.yaml 元数据 + 模板文件文本。"""
    meta = BundleMeta.model_validate(yaml.safe_load((bundle_dir / "bundle.yaml").read_bytes()))
    templates = {
        role: (bundle_dir / filename).read_text(encoding="utf-8")
        for role, filename in meta.templates.items()
    }
    return PromptBundle(meta=meta, templates=templates, content_hash=_hash_bundle(bundle_dir))


def _hash_bundle(bundle_dir: Path) -> str:
    """Bundle 整体哈希：文件名+内容的规范化摘要（sha256 前 16 位）。"""
    digest = hashlib.sha256()
    for file in sorted(bundle_dir.iterdir(), key=lambda f: f.name):
        if file.is_file():
            digest.update(file.name.encode("utf-8"))
            digest.update(file.read_bytes())
    return digest.hexdigest()[:16]


def _check_immutability(root: Path, current: dict[str, str]) -> None:
    """不可变校验：同版不同 hash 拒绝启动；通过则合并写回 hash 清单。"""
    manifest_path = root / _MANIFEST
    baseline: dict[str, str] = {}
    if manifest_path.exists():
        baseline = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key, new_hash in current.items():
        old_hash = baseline.get(key)
        if old_hash is not None and old_hash != new_hash:
            raise ValueError(
                f"Prompt '{key}' 内容已变更但版本未升级（hash {old_hash} → {new_hash}），请发布新版本目录"
            )
    merged = {**baseline, **current}
    manifest_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
