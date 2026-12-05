"""主动探测状态机测试：record_probe 恢复/重置冷却/元数据，业务 record() 路径不变。"""
from __future__ import annotations

from fast_llm_gateway.core.config import HealthCfg
from fast_llm_gateway.gateway.health import EndpointHealth, HealthStatus, HealthTracker


def _open_circuit(health: EndpointHealth, threshold: int = 5) -> None:
    """用连续失败把状态机打入熔断。"""
    for _ in range(threshold):
        health.record(False)
    assert health.status is HealthStatus.CIRCUIT_OPEN


def test_probe_success_recovers_from_open():
    """验证探测成功从熔断直接恢复 healthy（连续失败清零，端点放行）。"""
    health = EndpointHealth(HealthCfg())
    _open_circuit(health)
    health.record_probe(True)
    assert health.status is HealthStatus.HEALTHY
    assert health.allow_request() is True
    assert health.last_probe_ok is True


def test_probe_failure_resets_cooldown(no_real_wait):
    """验证探测失败重置冷却计时保持熔断（原冷却剩余时间作废）。"""
    health = EndpointHealth(HealthCfg(cooldown_seconds=30.0))
    _open_circuit(health)
    no_real_wait.advance(20.0)          # 原冷却已过半
    health.record_probe(False)
    assert health.status is HealthStatus.CIRCUIT_OPEN
    no_real_wait.advance(29.0)          # 重置后仅过 29s：仍熔断（原节奏下半程已过）
    assert health.status is HealthStatus.CIRCUIT_OPEN
    no_real_wait.advance(1.5)           # 重置后满 30s：自动转半开
    assert health.status is HealthStatus.HALF_OPEN


def test_probe_metadata_recorded(no_real_wait):
    """验证探测元数据记录：last_probe_at/last_probe_ok 随回执更新，无探测时为 None。"""
    tracker = HealthTracker(HealthCfg())
    health = tracker.of("fake-a/model-x")
    assert health.last_probe_at is None and health.last_probe_ok is None
    _open_circuit(health)
    no_real_wait.advance(5.0)
    health.record_probe(False)
    assert health.last_probe_at is not None and health.last_probe_ok is False
    health.record_probe(True)
    assert health.last_probe_ok is True
    # 业务 record() 路径不受影响：滑窗与连续失败照常（探测不进滑窗）
    health.record(True, ttft_ms=123.0)
    assert health.score == 1 / 6  # 窗口 = 5 业务失败 + 1 业务成功，探测未追加样本
    assert health.p50_ttft_ms == 123.0
