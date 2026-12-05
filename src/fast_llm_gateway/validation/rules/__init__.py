"""规则执行器包：四类规则的统一执行入口。

每个模块实现 check(content, rule) -> str | None：返回违规摘要或 None（通过）。
"""

from . import business_rule, closed_enum, enum, regex

# 规则类型 → 执行函数：新增规则类型在此登记
CHECKS = {
    "regex": regex.check,
    "enum": enum.check,
    "closed_enum": closed_enum.check,
    "business_rule": business_rule.check,
}

__all__ = ["CHECKS", "regex", "enum", "closed_enum", "business_rule"]
