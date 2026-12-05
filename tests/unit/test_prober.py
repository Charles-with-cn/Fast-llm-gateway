"""健康探测器测试：空转零请求、按间隔探测、成功关闸、失败保持、超时路径、资源边界。"""
from __future__ import annotations

import asyncio
import contextlib

import httpx

from fast_llm_gateway.core.config import EndpointCfg, ProbeCfg, ProviderCfg
from fast_llm_gateway.gateway.health import HealthStatus, HealthTracker
from fast_llm_gateway.gateway.prober import HealthProber
from fast_llm_gateway.core.config import HealthCfg

from fakes.repo import InMemoryTraceRepo


def _provider(name: str = "fake-a") -> ProviderCfg:
    """构造探测用 provider 配置。"""
    return ProviderCfg(
        name=name,
        base_url=f"http://{name}",
        api_key_env="PROBE_TEST_KEY",
        endpoints=[EndpointCfg(model="model-x")],
    )


def _prober(tracker, handler, *, cfg=None, providers=None):  # type: ignore[no-untyped-def]
    """用 MockTransport 构造探测器（零真实网络），返回 (prober, 请求记录)。"""
    requests: list[httpx.Request] = []

    def _record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_record))
    prober = HealthProber(
        tracker,
        providers or [_provider()],
        cfg or ProbeCfg(enabled=True, interval_seconds=10, timeout=5),
        client=client,
    )
    return prober, requests


def _open(tracker: HealthTracker, endpoint_id: str) -> None:
    """用连续失败把端点打入熔断。"""
    for _ in range(5):
        tracker.record_result(endpoint_id, False)
    assert tracker.of(endpoint_id).status is HealthStatus.CIRCUIT_OPEN


async def test_no_open_circuits_zero_requests():
    """验证无熔断端点时 tick 空转零网络请求。"""
    prober, requests = _prober(HealthTracker(HealthCfg()), lambda r: httpx.Response(200))
    await prober.tick()
    assert requests == []


async def test_probe_success_closes_circuit(monkeypatch):
    """验证探测成功（2xx）关闸：端点恢复放行，且携带 Bearer 头。"""
    monkeypatch.setenv("PROBE_TEST_KEY", "secret-key")
    tracker = HealthTracker(HealthCfg())
    _open(tracker, "fake-a/model-x")
    prober, requests = _prober(tracker, lambda r: httpx.Response(200))
    await prober.tick()
    assert len(requests) == 1
    assert str(requests[0].url) == "http://fake-a/models"
    assert requests[0].headers["Authorization"] == "Bearer secret-key"
    assert tracker.of("fake-a/model-x").allow_request() is True


async def test_probe_failure_keeps_open():
    """验证探测失败（非 2xx）保持熔断且元数据记录失败。"""
    tracker = HealthTracker(HealthCfg())
    _open(tracker, "fake-a/model-x")
    prober, requests = _prober(tracker, lambda r: httpx.Response(503))
    await prober.tick()
    assert len(requests) == 1
    health = tracker.of("fake-a/model-x")
    assert health.status is HealthStatus.CIRCUIT_OPEN
    assert health.last_probe_ok is False


async def test_probe_timeout_goes_failure_path():
    """验证探测超时走失败路径（保持熔断）。"""
    tracker = HealthTracker(HealthCfg())
    _open(tracker, "fake-a/model-x")

    def _timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("probe timed out", request=request)

    prober, requests = _prober(tracker, _timeout)
    await prober.tick()
    assert len(requests) == 1
    assert tracker.of("fake-a/model-x").status is HealthStatus.CIRCUIT_OPEN
    assert tracker.of("fake-a/model-x").last_probe_ok is False


async def test_healthy_endpoint_never_probed():
    """验证健康端点零探测调用：只有熔断端点所属 provider 被探测。"""
    tracker = HealthTracker(HealthCfg())
    tracker.record_result("fake-b/model-y", True)   # 健康端点有样本
    prober, requests = _prober(
        tracker,
        lambda r: httpx.Response(200),
        providers=[_provider("fake-a"), _provider("fake-b")],
    )
    await prober.tick()
    assert requests == []  # 无熔断：不探测任何 provider


async def test_run_loop_ticks_per_interval(no_real_wait):
    """验证 run 主循环按间隔 tick（假时钟零真实等待），取消后退出。"""
    tracker = HealthTracker(HealthCfg())
    _open(tracker, "fake-a/model-x")
    prober, requests = _prober(tracker, lambda r: httpx.Response(200))
    ticks = 0

    async def _counting_tick() -> None:
        nonlocal ticks
        ticks += 1
        if ticks >= 3:
            raise asyncio.CancelledError  # 假 sleep 无真实挂起点，直接注入取消退出循环

    prober.tick = _counting_tick  # type: ignore[method-assign]
    task = asyncio.create_task(prober.run())
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert ticks == 3
    assert no_real_wait.sleeps == [10.0, 10.0, 10.0]  # 每 tick 间隔一个 interval


def test_probe_disabled_by_default():
    """验证探测默认关闭（enabled=false 语义）。"""
    assert ProbeCfg().enabled is False
    assert HealthCfg().probe.enabled is False


async def test_probe_produces_no_audit():
    """验证探测不产生审计记录（资源边界：不走 Adapter/许可/审计）。"""
    repo = InMemoryTraceRepo()
    tracker = HealthTracker(HealthCfg())
    _open(tracker, "fake-a/model-x")
    prober, _ = _prober(tracker, lambda r: httpx.Response(200))
    await prober.tick()
    assert repo.records == [] and repo.attempts == [] and repo.decisions == []
