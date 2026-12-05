"""L4 语义校验引擎：对输出执行别名绑定的业务规则集，聚合成违规明细。

- 提取：能解析为 JSON 且有 path 则按点分路径取值，否则全文即值（不做 JSONPath）。
- 执行：单规则异常（如提取失败）记为违规而非抛出——坏数据本身就是语义违规。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .manager import RuleSet, RulesetRegistry
from .rules import CHECKS

if TYPE_CHECKING:
    from ..core.config import RuleRefCfg


def _extract(content: str, path: str | None) -> Any:
    """提取待校验值：JSON 解析成功且有 path 则按点分路径取值；失败或无 path 则全文即值。

    path 命中失败（键不存在/路径穿越非映射）抛 KeyError，由调用方按违规处理。
    """
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content  # 非 JSON：全文即值
    if not path:
        return content  # 无 path：全文即值
    current: Any = data
    for key in path.split("."):
        if isinstance(current, dict) and key in current:
            current = current[key]
        else:
            raise KeyError(f"path '{path}' 在输出中不存在")
    return current


@dataclass
class Violation:
    """单条规则违规明细（进审计，不含完整 Prompt/响应原文）。"""

    rule_id: str  # 规则标识
    type: str  # 规则类型
    summary: str  # 违规摘要
    on_fail: str  # 违规动作（audit_only / truncate）
    ruleset: str  # 规则集引用（"name@version#hash"）


class SemanticValidator:
    """语义校验器：逐引用逐规则执行，返回全部违规明细。"""

    def __init__(self, registry: RulesetRegistry):
        self._registry = registry

    def validate(self, content: str, refs: list[RuleRefCfg]) -> list[Violation]:
        """对 content 执行 refs 引用的全部规则；返回违规列表（空列表表示全部通过）。"""
        violations: list[Violation] = []
        for ref in refs:
            ruleset: RuleSet = self._registry.get(ref.name, ref.version)
            label = f"{ruleset.name}@{ruleset.version}#{ruleset.content_hash}"
            for rule in ruleset.rules:
                try:
                    summary = CHECKS[rule.type](content, rule)
                except Exception as exc:  # 规则执行异常（如提取失败）记为违规而非抛出
                    summary = f"rule execution failed: {exc}"
                if summary is not None:
                    violations.append(
                        Violation(
                            rule_id=rule.id,
                            type=rule.type,
                            summary=summary,
                            on_fail=rule.on_fail,
                            ruleset=label,
                        )
                    )
        return violations
