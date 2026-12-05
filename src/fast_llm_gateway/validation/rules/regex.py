"""regex 规则：提取值必须满足 re.fullmatch(pattern, 值)（全串匹配语义）。"""

from __future__ import annotations

import re

from ..manager import RuleCfg


def check(content: str, rule: RuleCfg) -> str | None:
    """执行正则校验：不匹配返回违规摘要，匹配返回 None。"""
    from ..semantic import _extract  # 延迟导入避免循环依赖

    value = _extract(content, rule.path)
    pattern = rule.params["pattern"]
    if not re.fullmatch(pattern, str(value)):
        return f"value {value!r} does not match pattern {pattern!r}"
    return None
