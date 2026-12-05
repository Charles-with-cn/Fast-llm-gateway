"""重试与预算单元测试：层白名单、Retry-After、预算终止、调用次数与 fallback 轨迹。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.events import Done

from fakes.adapter import FakeAdapter, ok_events


@pytest.fixture(autouse=True)
def _fast(no_real_wait):  # noqa: ARG001 - 夹具注入即生效
    """重试测试模块全员消除真实等待（假 sleep + 假时钟）。"""


def _err(code: ErrorCode, layer: Layer, retry_after: float | None = None) -> DomainError:
    """构造领域错误。"""
    return DomainError(code, "boom", layer=layer, retry_after=retry_after)


async def _drain(stream) -> list:  # type: ignore[no-untyped-def]
    """消费事件流为列表。"""
    return [event async for event in stream]


async def test_non_retryable_single_call(make_engine, make_entry, chat_req, no_real_wait):
    """验证不可重试错误只调用一次。"""
    # SCHEMA_VIOLATION 不可重试也不可 fallback，但这里用不可重试可 fallback 的 AUTH_FAILED 验证单端点只调一次
    entries = [make_entry("fake-a/model-x", [_err(ErrorCode.SCHEMA_VIOLATION, Layer.SEMANTIC)])]
    engine, repo, _health = make_engine(entries)
    with pytest.raises(DomainError):
        await _drain(engine.chat_stream(chat_req))
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 1


async def test_429_retry_within_budget(make_engine, make_entry, chat_req, no_real_wait):
    """验证 429 在预算内重试且等待时长等于 Retry-After。"""
    entries = [make_entry("fake-a/model-x", [
        _err(ErrorCode.RATE_LIMITED, Layer.PROVIDER, retry_after=2.0),
        ok_events(),
    ])]
    engine, repo, _health = make_engine(entries)
    events = await _drain(engine.chat_stream(chat_req))
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 2
    assert no_real_wait.sleeps == [2.0]  # 尊重 Retry-After
    assert isinstance(events[-1], Done)


async def test_backoff_exceeds_budget_stops(make_engine, make_entry, chat_req, test_cfg, no_real_wait):
    """验证下次退避超剩余预算时立即终止不重试。"""
    cfg, _pv = test_cfg
    cfg.aliases["agent-fast"].budget.total_timeout = 1.0  # 只够一次 0.5s 退避
    entries = [
        make_entry("fake-a/model-x", [_err(ErrorCode.TIMEOUT, Layer.TRANSPORT)]),
        make_entry("fake-b/model-y", [ok_events()]),
    ]
    engine, _repo, _health = make_engine(entries)
    events = await _drain(engine.chat_stream(chat_req))
    adapter_a: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter_a.calls) == 2  # 首次 + 一次退避内重试，超预算即停
    assert no_real_wait.sleeps == [0.5]
    assert isinstance(events[-1], Done)  # fallback 到 fake-b 成功


async def test_sdk_retry_disabled():
    """验证 Adapter 传输层无重试配置（防回归）。"""
    import httpx

    from fast_llm_gateway.core.config import EndpointCfg, ProviderCfg
    from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
    from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter

    adapter = OpenAICompatibleAdapter(
        name="fake-a/model-x",
        capabilities=Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS]),
        provider=ProviderCfg(
            name="fake-a", base_url="http://fake", api_key_env="FAKE_KEY",
            endpoints=[EndpointCfg(model="model-x")],
        ),
        model="model-x",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"")),
    )
    # 传输层就是注入的 MockTransport：没有任何重试包装
    assert isinstance(adapter._client._transport, httpx.MockTransport)


async def test_attempts_recorded(make_engine, make_entry, chat_req, no_real_wait):
    """验证 repo.attempts 总数等于 adapter 真实调用次数。"""
    entries = [make_entry("fake-a/model-x", [
        _err(ErrorCode.TIMEOUT, Layer.TRANSPORT),
        _err(ErrorCode.TIMEOUT, Layer.TRANSPORT),
        ok_events(),
    ])]
    engine, repo, _health = make_engine(entries)
    await _drain(engine.chat_stream(chat_req))
    adapter: FakeAdapter = entries[0].adapter  # type: ignore[assignment]
    assert len(adapter.calls) == 3
    assert len(repo.attempts) == 3
    assert [a.attempt_no for a in repo.attempts] == [1, 2, 3]
    assert repo.attempts[0].layer_failed == Layer.TRANSPORT.value
    assert repo.attempts[-1].layer_failed is None  # 成功跳无失败层级


async def test_fallback_exhausts_chain(make_engine, make_entry, chat_req, no_real_wait):
    """验证链耗尽抛 all_providers_exhausted 且携带完整 fallback 轨迹。"""
    entries = [
        make_entry("fake-a/model-x", [_err(ErrorCode.AUTH_FAILED, Layer.PROVIDER)]),
        make_entry("fake-b/model-y", [_err(ErrorCode.AUTH_FAILED, Layer.PROVIDER)]),
    ]
    engine, _repo, _health = make_engine(entries)
    with pytest.raises(DomainError) as exc_info:
        await _drain(engine.chat_stream(chat_req))
    err = exc_info.value
    assert err.code is ErrorCode.ALL_PROVIDERS_EXHAUSTED
    assert err.detail["fallback_chain"] == ["fake-a/model-x", "fake-b/model-y"]
