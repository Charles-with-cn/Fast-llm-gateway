"""enum 规则：提取值必须属于 values 集合（含额外字段的 JSON 输出也允许）。"""

from __future__ import annotations

from ..manager import RuleCfg


def check(content: str, rule: RuleCfg) -> str | None:
    """执行枚举校验：值不在 values 中返回违规摘要，否则返回 None。"""
    from ..semantic import _extract  # 延迟导入避免循环依赖

    value = _extract(content, rule.path)
    values = rule.params["values"]
    if value not in values:
        return f"value {value!r} not in {values!r}"
    return None
