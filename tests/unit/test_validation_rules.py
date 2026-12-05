"""四类业务规则执行器测试：通过/违规、全串匹配、严格封闭枚举、声明式操作符。"""
from __future__ import annotations

from fast_llm_gateway.validation.manager import RuleCfg
from fast_llm_gateway.validation.rules import business_rule, closed_enum, enum, regex


def test_regex_pass_and_fail():
    """验证 regex 规则：匹配通过、不匹配违规。"""
    rule = RuleCfg(id="r1", type="regex", params={"pattern": r"\d+"})
    assert regex.check("123", rule) is None
    assert regex.check("abc", rule) is not None


def test_regex_fullmatch_semantics():
    """验证 regex 为全串匹配语义：部分匹配记违规。"""
    rule = RuleCfg(id="r2", type="regex", params={"pattern": r"\d+"})
    assert regex.check("12a", rule) is not None
    assert regex.check("abc123", rule) is not None


def test_regex_with_path_extraction():
    """验证 regex 经点分路径提取值后校验。"""
    rule = RuleCfg(id="r3", type="regex", path="score", params={"pattern": r"\d+"})
    assert regex.check('{"score": "85"}', rule) is None
    assert regex.check('{"score": "abc"}', rule) is not None


def test_enum_pass_and_fail():
    """验证 enum 规则：值在集合内通过、不在违规。"""
    rule = RuleCfg(id="r4", type="enum", params={"values": ["a", "b"]})
    assert enum.check("a", rule) is None
    assert enum.check("c", rule) is not None


def test_closed_enum_strict_rejection():
    """验证 closed_enum 严格相等：含任何额外文本即违规。"""
    rule = RuleCfg(id="r5", type="closed_enum", params={"values": ["positive", "negative"]})
    assert closed_enum.check(" positive ", rule) is None
    assert closed_enum.check("positive extra", rule) is not None
    assert closed_enum.check("unknown", rule) is not None


def test_business_rule_range():
    """验证 range 操作符：区间内通过、越界违规、非数值记违规并注明。"""
    rule = RuleCfg(id="r6", type="business_rule", path="score",
                   params={"range": {"min": 0, "max": 100}})
    assert business_rule.check('{"score": 85}', rule) is None
    assert business_rule.check('{"score": 150}', rule) is not None
    violation = business_rule.check('{"score": "abc"}', rule)
    assert violation is not None and "not numeric" in violation


def test_business_rule_compare():
    """验证 compare 操作符：gte 满足通过、不满足违规。"""
    rule = RuleCfg(id="r7", type="business_rule", path="score",
                   params={"compare": {"op": "gte", "value": 60}})
    assert business_rule.check('{"score": 85}', rule) is None
    assert business_rule.check('{"score": 50}', rule) is not None


def test_business_rule_cross_field():
    """验证 cross_field 操作符：path 值大于 right 路径值通过，否则违规。"""
    rule = RuleCfg(id="r8", type="business_rule", path="a",
                   params={"cross_field": {"op": "gt", "right": "b"}})
    assert business_rule.check('{"a": 5, "b": 3}', rule) is None
    assert business_rule.check('{"a": 2, "b": 3}', rule) is not None
