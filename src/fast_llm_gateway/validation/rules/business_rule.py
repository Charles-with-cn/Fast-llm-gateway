"""business_rule 规则：声明式业务操作符校验（禁 eval，操作符由加载期白名单保证）。

支持三种操作符：
- range{min,max}：数值区间校验，非数值记违规并注明
- compare{op,value}：与常量比较，op ∈ gte/lte/gt/lt/eq/ne
- cross_field{op,right}：path 值与 right 点分路径值比较
"""

from __future__ import annotations

from typing import Any

from ..manager import RuleCfg

# 排序类操作符（要求数值）
_ORDER_OPS = ("gte", "lte", "gt", "lt")
# 等值类操作符（允许原始值比较）
_EQ_OPS = ("eq", "ne")


def _to_number(value: Any) -> float | None:
    """数值归一：布尔与非数值返回 None（None 表示"非数值"，由调用方记违规）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _compare(left: Any, op: str, right: Any) -> bool | None:
    """通用比较：排序类要求两侧数值（任一侧非数值返回 None），等值类按原始值比较。"""
    if op in _ORDER_OPS:
        ln, rn = _to_number(left), _to_number(right)
        if ln is None or rn is None:
            return None
        return {"gte": ln >= rn, "lte": ln <= rn, "gt": ln > rn, "lt": ln < rn}[op]
    return {"eq": left == right, "ne": left != right}[op]


def check(content: str, rule: RuleCfg) -> str | None:
    """执行业务规则校验：返回违规摘要或 None；提取失败与非数值由调用方/本函数记违规。"""
    from ..semantic import _extract  # 延迟导入避免循环依赖

    value = _extract(content, rule.path)
    params = rule.params

    if "range" in params:  # 数值区间
        r = params["range"]
        n = _to_number(value)
        if n is None:
            return f"value {value!r} is not numeric for range check"
        if not (r["min"] <= n <= r["max"]):
            return f"value {n} out of range [{r['min']}, {r['max']}]"
        return None

    if "compare" in params:  # 与常量比较
        c = params["compare"]
        result = _compare(value, c["op"], c["value"])
        if result is None:
            return f"value {value!r} is not numeric for {c['op']} comparison"
        if not result:
            return f"value {value!r} violates {c['op']} {c['value']!r}"
        return None

    if "cross_field" in params:  # 与另一字段比较
        c = params["cross_field"]
        other = _extract(content, c["right"])
        result = _compare(value, c["op"], other)
        if result is None:
            return f"values {value!r} and {other!r} not comparable for {c['op']}"
        if not result:
            return f"value {value!r} at path {rule.path!r} violates {c['op']} vs {c['right']!r} ({other!r})"
        return None

    return f"unknown business_rule operator in params {sorted(params)!r}"  # 加载期已拒绝，防御兜底
