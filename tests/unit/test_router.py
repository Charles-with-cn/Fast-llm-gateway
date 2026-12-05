"""Router 单元测试：能力过滤、评分排序、稳定决胜、策略过滤与决策记录。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.core.config import PriceEntry
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role, ToolDefinition
from datetime import date

from fakes.adapter import ok_events


def _price(input_per_1m: float, output_per_1m: float) -> list[PriceEntry]:
    """构造单条价格表。"""
    return [PriceEntry(effective_from=date(2025, 1, 1), input_per_1m=input_per_1m, output_per_1m=output_per_1m)]


def _resolve(make_engine, make_entry, entries, chat_req):  # type: ignore[no-untyped-def]
    """组装 engine 并执行路由解析。"""
    engine, repo, health = make_engine(entries)
    return engine._router.resolve(chat_req), repo, health


async def test_capability_filter_rejects(make_engine, make_entry, chat_req):
    """验证能力缺口端点被剔除且拒绝原因记为 capability。"""
    caps_no_tools = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], tools=False)
    caps_tools = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], tools=True)
    entries = [
        make_entry("fake-a/model-x", [ok_events()], capabilities=caps_no_tools),
        make_entry("fake-b/model-y", [ok_events()], capabilities=caps_tools),
    ]
    chat_req.tools = [ToolDefinition(name="t", parameters={})]
    (decision, _alias), _repo, _health = _resolve(make_engine, make_entry, entries, chat_req)
    assert decision.ordered == ["fake-b/model-y"]
    assert decision.rejected[0].endpoint == "fake-a/model-x"
    assert decision.rejected[0].step == "capability"
    assert "tools" in decision.rejected[0].reason


async def test_scoring_order(make_engine, make_entry, chat_req):
    """验证评分降序即 fallback 顺序，首元素为 winner。"""
    entries = [
        make_entry("fake-a/model-x", [ok_events()], priority=10, prices=_price(0.10, 0.40)),
        make_entry("fake-b/model-y", [ok_events()], priority=5, prices=_price(0.50, 0.50)),
    ]
    (decision, _alias), _repo, _health = _resolve(make_engine, make_entry, entries, chat_req)
    assert decision.ordered == ["fake-a/model-x", "fake-b/model-y"]
    assert decision.scores["fake-a/model-x"] > decision.scores["fake-b/model-y"]


async def test_tie_break_stable(make_engine, make_entry, chat_req):
    """验证评分相同按配置顺序稳定决胜。"""
    entries = [
        make_entry("fake-a/model-x", [ok_events()], priority=5, prices=_price(0.50, 0.50)),
        make_entry("fake-b/model-y", [ok_events()], priority=5, prices=_price(0.50, 0.50)),
    ]
    (decision, _alias), _repo, _health = _resolve(make_engine, make_entry, entries, chat_req)
    assert decision.scores["fake-a/model-x"] == decision.scores["fake-b/model-y"]
    assert decision.ordered == ["fake-a/model-x", "fake-b/model-y"]  # 配置顺序


async def test_circuit_open_filtered(make_engine, make_entry, chat_req, test_cfg):
    """验证熔断端点被策略过滤剔除，原因记 circuit_open。"""
    entries = [
        make_entry("fake-a/model-x", [ok_events()]),
        make_entry("fake-b/model-y", [ok_events()]),
    ]
    engine, _repo, health = make_engine(entries)
    for _ in range(test_cfg[0].health.failure_threshold):
        health.record_result("fake-a/model-x", False)
    decision, _alias = engine._router.resolve(chat_req)
    assert decision.ordered == ["fake-b/model-y"]
    assert decision.rejected[0].step == "policy"
    assert decision.rejected[0].reason == "circuit_open"


async def test_policy_version_recorded(make_engine, make_entry, chat_req, test_cfg):
    """验证决策记录携带 policy_version。"""
    entries = [make_entry("fake-a/model-x", [ok_events()])]
    engine, _repo, _health = make_engine(entries)
    decision, _alias = engine._router.resolve(chat_req)
    assert decision.policy_version == test_cfg[1]


async def test_no_eligible_raises(make_engine, make_entry, chat_req):
    """验证全拒时抛 all_providers_exhausted 且携带全部拒绝明细。"""
    entries = [
        make_entry("fake-a/model-x", [ok_events()]),
        make_entry("fake-b/model-y", [ok_events()]),
    ]
    engine, _repo, health = make_engine(entries)
    for endpoint_id in ("fake-a/model-x", "fake-b/model-y"):
        for _ in range(5):
            health.record_result(endpoint_id, False)
    with pytest.raises(DomainError) as exc_info:
        engine._router.resolve(chat_req)
    err = exc_info.value
    assert err.code is ErrorCode.ALL_PROVIDERS_EXHAUSTED
    assert len(err.detail["rejected"]) == 2


async def test_unknown_alias(make_engine, make_entry):
    """验证未命中别名抛 unknown_model_alias。"""
    entries = [make_entry("fake-a/model-x", [ok_events()])]
    engine, _repo, _health = make_engine(entries)
    req = ChatRequest(
        request_id="r", requested_model="no-such-alias",
        messages=[Message(role=Role.USER, content="hi")],
    )
    with pytest.raises(DomainError) as exc_info:
        engine._router.resolve(req)
    assert exc_info.value.code is ErrorCode.UNKNOWN_MODEL_ALIAS
