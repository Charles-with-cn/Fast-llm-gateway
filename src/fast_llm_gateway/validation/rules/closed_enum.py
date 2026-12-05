"""closed_enum 规则：全文必须严格等于 values 之一（含任何额外文本即违规）。"""

from __future__ import annotations

from ..manager import RuleCfg


def check(content: str, rule: RuleCfg) -> str | None:
    """执行封闭枚举校验：content.strip() 严格相等才通过，否则返回违规摘要。"""
    values = rule.params["values"]
    stripped = content.strip()
    if stripped not in values:
        return f"content {stripped[:100]!r} is not exactly one of {values!r}"
    return None
