"""健康状态机单元测试：熔断阈值、冷却半开、探测迁移、滑窗与健康分。"""
from __future__ import annotations

import time

from fast_llm_gateway.core.config import HealthCfg
from fast_llm_gateway.gateway.health import EndpointHealth, HealthStatus, HealthTracker


def _health(**kwargs) -> EndpointHealth:  # type: ignore[no-untyped-def]
    """构造默认参数的健康状态机。"""
    cfg = HealthCfg(**kwargs)
    return EndpointHealth(cfg)


def test_circuit_opens_after_threshold():
    """验证连续失败达阈值触发熔断。"""
    health = _health(failure_threshold=5)
    for _ in range(4):
        health.record(False)
    assert health.status is HealthStatus.HEALTHY  # 未达阈值不熔断
    health.record(False)
    assert health.status is HealthStatus.CIRCUIT_OPEN
    assert health.allow_request() is False


def test_cooldown_to_half_open(monkeypatch):
    """验证冷却期结束自动转半开。"""
    now = {"t": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: now["t"])
    health = _health(failure_threshold=1, cooldown_seconds=30.0)
    health.record(False)
    assert health.status is HealthStatus.CIRCUIT_OPEN
    now["t"] += 31.0
    assert health.status is HealthStatus.HALF_OPEN


def test_half_open_probe_success(monkeypatch):
    """验证探测成功关闭熔断回 healthy。"""
    now = {"t": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: now["t"])
    health = _health(failure_threshold=1, cooldown_seconds=30.0)
    health.record(False)
    now["t"] += 31.0
    assert health.allow_request() is True  # 半开放行探测
    health.record(True)
    assert health.status is HealthStatus.HEALTHY


def test_half_open_probe_failure(monkeypatch):
    """验证探测失败重新熔断并重新计时。"""
    now = {"t": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: now["t"])
    health = _health(failure_threshold=1, cooldown_seconds=30.0)
    health.record(False)
    now["t"] += 31.0
    assert health.allow_request() is True
    health.record(False)
    assert health.status is HealthStatus.CIRCUIT_OPEN
    assert health.allow_request() is False  # 重新熔断：冷却期内不再放行
    now["t"] += 29.0
    assert health.status is HealthStatus.CIRCUIT_OPEN  # 重新计时：29s 不足冷却期


def test_window_slides():
    """验证滑动窗口只统计最近 N 次。"""
    health = _health(window_size=5, failure_threshold=100)
    for _ in range(5):
        health.record(True)
    assert health.score == 1.0
    for _ in range(5):
        health.record(False)
    assert health.score == 0.0  # 窗口内只剩最近 5 次失败


def test_score_default_without_samples():
    """验证无样本时健康分为 1.0。"""
    assert _health().score == 1.0
    assert HealthTracker(HealthCfg()).of("any/endpoint").score == 1.0
