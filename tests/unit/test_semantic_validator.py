"""语义校验器与引擎接线测试：多规则聚合、提取失败记违规、truncate 触发 422 语义错误。"""
from __future__ import annotations

import re

import pytest

from fast_llm_gateway.core.config import RuleRefCfg
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role
from fast_llm_gateway.validation.manager import RulesetRegistry
from fast_llm_gateway.validation.semantic import SemanticValidator

from conftest import VALIDATION_FIXTURES
from fakes.adapter import ok_events

_REFS = [RuleRefCfg(name="ticket_rules", version="v1")]


def test_multi_rule_aggregation():
    """验证多规则聚合：同一内容触发多条违规时明细全收且规则集标签格式正确。"""
    validator = SemanticValidator(RulesetRegistry.from_directory(VALIDATION_FIXTURES))
    violations = validator.validate("MAYBE", _REFS)
    assert {v.rule_id for v in violations} == {"verdict_enum", "verdict_with_score"}
    assert all(re.fullmatch(r"ticket_rules@v1#[0-9a-f]{16}", v.ruleset) for v in violations)


def test_extraction_failure_recorded_as_violation(tmp_path):
    """验证提取失败（path 未命中）记为违规而非抛出——坏数据本身就是语义违规。"""
    directory = tmp_path / "rs" / "v1"
    directory.mkdir(parents=True)
    (directory / "rules.yaml").write_text(
        "name: rs\nversion: v1\nrules:\n"
        "  - id: r1\n    type: business_rule\n    path: missing.key\n"
        "    params: { range: { min: 0, max: 1 } }\n",
        encoding="utf-8",
    )
    validator = SemanticValidator(RulesetRegistry.from_directory(tmp_path))
    violations = validator.validate('{"a": 1}', [RuleRefCfg(name="rs", version="v1")])
    assert len(violations) == 1
    assert "rule execution failed" in violations[0].summary


async def test_truncate_raises_business_rule_violation(make_engine, make_entry):
    """验证 truncate 违规触发 BUSINESS_RULE_VIOLATION（layer=SEMANTIC，不可重试/fallback，message 无明细）。"""
    entries = [make_entry("fake-a/model-x", [ok_events(text="MAYBE")])]
    engine, repo, _ = make_engine(entries)
    req = ChatRequest(
        request_id="req_semantic",
        requested_model="agent-moderated",
        messages=[Message(role=Role.USER, content="review this ticket")],
    )
    with pytest.raises(DomainError) as exc_info:
        await engine.chat(req)
    err = exc_info.value
    assert err.code is ErrorCode.BUSINESS_RULE_VIOLATION
    assert err.layer is Layer.SEMANTIC
    assert err.retryable is False
    assert err.fallbackable is False
    assert err.message == "Output violates business rules"
    assert "MAYBE" not in err.message
    # 审计：违规摘要与规则集引用落 Trace
    trace = repo.records[0]
    assert trace.semantic_ruleset is not None and trace.semantic_ruleset.startswith("ticket_rules@v1#")
    assert trace.semantic_violations is not None and "verdict_enum" in trace.semantic_violations
