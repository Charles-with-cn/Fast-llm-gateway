"""可观测性测试：Trace 九维度完整性、成本冻结、密钥不泄露与指标标签白名单。"""
from __future__ import annotations

import json
import logging
from datetime import date

import httpx
import pytest

from fast_llm_gateway.audit import metrics as gw_metrics
from fast_llm_gateway.core.config import EndpointCfg, PriceEntry, ProviderCfg
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter

from fakes.adapter import FakeAdapter, ok_events

_PRICES = [
    PriceEntry(effective_from=date(2025, 1, 1), input_per_1m=1.0, output_per_1m=2.0),
    PriceEntry(effective_from=date(2026, 1, 1), input_per_1m=0.5, output_per_1m=1.0),
]


def _two_entries(make_entry):  # type: ignore[no-untyped-def]
    """构造双端点（a 正常、b 正常，均带价格表）。"""
    return [
        make_entry("fake-a/model-x", [ok_events()], priority=10, prices=_PRICES),
        make_entry("fake-b/model-y", [ok_events(resolved_model="fake-b/model-y")], priority=5, prices=_PRICES),
    ]


async def _drain(stream) -> list:  # type: ignore[no-untyped-def]
    """消费事件流为列表。"""
    return [event async for event in stream]


async def test_success_trace_complete(make_engine, make_entry, chat_req):
    """验证成功调用 Trace 九维度字段齐全。"""
    engine, repo, _health = make_engine(_two_entries(make_entry))
    await _drain(engine.chat_stream(chat_req))
    assert len(repo.records) == 1
    record = repo.records[0]
    assert record.call_id == "req_test"                       # 关联标识
    assert record.provider == "fake-a"                        # 模型路由
    assert record.resolved_model == "fake-a/model-x"
    assert record.usage is not None and record.usage["total_tokens"] == 15  # 用量
    assert "time_to_first_token_ms" in record.latency_breakdown             # 延迟
    assert record.retry_count == 0                            # 可靠性
    assert record.fallback_chain == ["fake-a/model-x"]
    assert record.terminal_state == "completed"               # 结果与终态
    assert record.output_validation == "skipped"
    assert record.error_code is None                          # 错误
    assert record.cost is not None                            # 成本
    assert len(repo.decisions) == 1                           # 决策记录同步落库


async def test_retry_trace_complete(make_engine, make_entry, chat_req, no_real_wait):
    """验证重试成功也产生完整 Trace 且 attempts≥2。"""
    err = DomainError(ErrorCode.TIMEOUT, "boom", layer=Layer.TRANSPORT)
    entries = [make_entry("fake-a/model-x", [err, ok_events()], prices=_PRICES)]
    engine, repo, _health = make_engine(entries)
    await _drain(engine.chat_stream(chat_req))
    assert len(repo.records) == 1
    assert repo.records[0].terminal_state == "completed"
    assert len(repo.attempts) == 2  # 每次真实调用一条尝试记录
    assert repo.records[0].retry_count == 1


async def test_fallback_trace_complete(make_engine, make_entry, chat_req):
    """验证 fallback 成功：resolved_model 为第二端点、fallback_chain 完整。"""
    err = DomainError(ErrorCode.AUTH_FAILED, "denied", layer=Layer.PROVIDER)
    entries = [
        make_entry("fake-a/model-x", [err], prices=_PRICES),
        make_entry("fake-b/model-y", [ok_events(resolved_model="fake-b/model-y")], prices=_PRICES),
    ]
    engine, repo, _health = make_engine(entries)
    await _drain(engine.chat_stream(chat_req))
    assert len(repo.records) == 2  # 每个端点一份 Trace
    failed, succeeded = repo.records
    assert failed.error_code == "auth_failed"
    assert failed.terminal_state == "failed"
    assert succeeded.resolved_model == "fake-b/model-y"
    assert succeeded.fallback_chain == ["fake-a/model-x", "fake-b/model-y"]


async def test_failure_trace_exists(make_engine, make_entry, chat_req):
    """验证最终失败也有 Trace 且 error_code 记录。"""
    chat_req.requested_model = "agent-structured"  # 单端点别名，无 fallback
    err = DomainError(ErrorCode.AUTH_FAILED, "denied", layer=Layer.PROVIDER)
    entries = [make_entry("fake-a/model-x", [err], prices=_PRICES)]
    engine, repo, _health = make_engine(entries)
    with pytest.raises(DomainError):
        await _drain(engine.chat_stream(chat_req))
    assert len(repo.records) == 1
    assert repo.records[0].error_code == "auth_failed"
    assert repo.records[0].terminal_state == "failed"
    assert repo.records[0].error_http_status == 502


async def test_requested_and_resolved_recorded(make_engine, make_entry, chat_req):
    """验证 requested_model 与 resolved_model 双记录。"""
    engine, repo, _health = make_engine(_two_entries(make_entry))
    await _drain(engine.chat_stream(chat_req))
    record = repo.records[0]
    assert record.requested_model == "agent-fast"
    assert record.resolved_model == "fake-a/model-x"


async def test_cost_frozen_with_price_version(make_engine, make_entry, chat_req):
    """验证成本写入时冻结且携带 price_version。"""
    engine, repo, _health = make_engine(_two_entries(make_entry))
    await _drain(engine.chat_stream(chat_req))
    cost = repo.records[0].cost
    assert cost is not None
    assert cost.price_version == "2026-01-01"  # 最新生效条目
    assert cost.total_cost > 0


async def test_no_secret_in_logs(monkeypatch, caplog):
    """验证日志与客户端可见错误中不含 API Key 与 Bearer 明文。"""
    monkeypatch.setenv("FAKE_SECRET", "sk-secret-abcdef")
    provider = ProviderCfg(
        name="fake-a", base_url="http://fake", api_key_env="FAKE_SECRET",
        endpoints=[EndpointCfg(model="model-x")],
    )

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid key sk-secret-abcdef"}})

    adapter = OpenAICompatibleAdapter(
        name="fake-a/model-x",
        capabilities=Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS]),
        provider=provider,
        model="model-x",
        transport=httpx.MockTransport(handler),
    )
    from fast_llm_gateway.domain.messages import ChatRequest, Message, Role

    req = ChatRequest(request_id="r", requested_model="agent-fast",
                      messages=[Message(role=Role.USER, content="hi")])
    with caplog.at_level(logging.WARNING):
        with pytest.raises(DomainError):
            await _drain(adapter.chat_stream(req))
    assert "sk-secret-abcdef" not in caplog.text
    assert "Bearer" not in caplog.text


def test_metrics_label_whitelist():
    """验证指标标签只含白名单字段。"""
    assert set(gw_metrics.REQUESTS._labelnames) == {"alias", "provider", "status", "error_code"}
    assert set(gw_metrics.TTFT._labelnames) == {"alias", "provider"}
    assert set(gw_metrics.TOTAL_LATENCY._labelnames) == {"alias", "provider"}
    assert set(gw_metrics.COST_USD._labelnames) == {"alias", "provider"}
