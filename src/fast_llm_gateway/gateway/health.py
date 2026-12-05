"""健康状态机：滑动窗口统计 + 两态熔断（healthy / circuit_open + 半开探测）。

数据全在内存：健康是瞬时判断，重启重置可接受；原始记录由 call_attempts 持久化。
"""
from __future__ import annotations

import statistics
import time
from collections import deque
from enum import StrEnum

from ..core.config import HealthCfg


class HealthStatus(StrEnum):
    """端点健康状态。"""

    HEALTHY = "healthy"            # 正常参与路由
    CIRCUIT_OPEN = "circuit_open"  # 熔断：Router 策略过滤阶段剔除
    HALF_OPEN = "half_open"        # 半开：冷却期后放行少量探测请求，过渡态非稳态


class EndpointHealth:
    """单端点健康状态机：滑动窗口 + 连续失败熔断 + 半开探测恢复。"""

    def __init__(self, cfg: HealthCfg) -> None:
        self._cfg = cfg
        self._results: deque[bool] = deque(maxlen=cfg.window_size)   # 成功=True 的滑动窗口
        self._ttfts: deque[float] = deque(maxlen=cfg.window_size)    # 首 token 延迟样本（毫秒）
        self._consecutive_failures = 0                               # 连续失败计数
        self._status = HealthStatus.HEALTHY
        self._opened_at = 0.0                                        # 熔断开启时刻（monotonic）
        self._probes_in_flight = 0                                   # 半开状态下在途探测数
        self.last_probe_at: float | None = None                      # 最近主动探测时刻（monotonic）
        self.last_probe_ok: bool | None = None                       # 最近主动探测结果

    @property
    def status(self) -> HealthStatus:
        """当前状态；熔断超过冷却期自动转入半开并清零探测计数。"""
        if (
            self._status is HealthStatus.CIRCUIT_OPEN
            and time.monotonic() - self._opened_at >= self._cfg.cooldown_seconds
        ):
            self._status = HealthStatus.HALF_OPEN
            self._probes_in_flight = 0
        return self._status

    def allow_request(self) -> bool:
        """是否放行请求：健康放行；半开按探测配额放行；熔断拒绝。"""
        current = self.status
        if current is HealthStatus.HEALTHY:
            return True
        if current is HealthStatus.HALF_OPEN and self._probes_in_flight < self._cfg.half_open_probes:
            self._probes_in_flight += 1
            return True
        return False

    def record(self, success: bool, ttft_ms: float | None = None) -> None:
        """记录一次调用结果，驱动滑窗统计与状态迁移。"""
        self._results.append(success)
        if ttft_ms is not None:
            self._ttfts.append(ttft_ms)
        self._consecutive_failures = 0 if success else self._consecutive_failures + 1

        current = self.status
        if current is HealthStatus.HALF_OPEN:
            # 探测结束：成功恢复健康，失败重新熔断并重新计时
            self._probes_in_flight = max(0, self._probes_in_flight - 1)
            if success:
                self._status = HealthStatus.HEALTHY
            else:
                self._status = HealthStatus.CIRCUIT_OPEN
                self._opened_at = time.monotonic()
        elif current is HealthStatus.HEALTHY and self._consecutive_failures >= self._cfg.failure_threshold:
            self._status = HealthStatus.CIRCUIT_OPEN
            self._opened_at = time.monotonic()

    def record_probe(self, success: bool) -> None:
        """主动探测回执：仅 CIRCUIT_OPEN 期间由探测器调用（业务 record() 路径不受影响）。

        成功 → 直接恢复 HEALTHY（连续失败清零）；失败 → 重置冷却计时保持熔断。
        非熔断期间到达的迟到回执不改变状态机，仅记录观测元数据。
        """
        self.last_probe_at = time.monotonic()
        self.last_probe_ok = success
        if self._status is not HealthStatus.CIRCUIT_OPEN:
            return  # 迟到回执：不改变状态机
        if success:
            self._status = HealthStatus.HEALTHY
            self._consecutive_failures = 0
        else:
            self._opened_at = time.monotonic()  # 重置冷却计时，保持熔断

    @property
    def score(self) -> float:
        """健康分，评分输入：窗口成功率 0~1，无样本返回 1.0。"""
        if not self._results:
            return 1.0
        return sum(self._results) / len(self._results)

    @property
    def p50_ttft_ms(self) -> float | None:
        """窗口内首 token 延迟中位数（毫秒），无样本返回 None。"""
        if not self._ttfts:
            return None
        return statistics.median(self._ttfts)


class HealthTracker:
    """全端点健康追踪器：按端点 id 惰性创建状态机。"""

    def __init__(self, cfg: HealthCfg) -> None:
        self._cfg = cfg
        self._endpoints: dict[str, EndpointHealth] = {}

    def of(self, endpoint_id: str) -> EndpointHealth:
        """取端点健康状态机，不存在则惰性创建。"""
        if endpoint_id not in self._endpoints:
            self._endpoints[endpoint_id] = EndpointHealth(self._cfg)
        return self._endpoints[endpoint_id]

    def record_result(self, endpoint_id: str, success: bool, ttft_ms: float | None = None) -> None:
        """记录端点调用结果，validation 管线/engine 调用入口。"""
        self.of(endpoint_id).record(success, ttft_ms)

    def open_circuits(self) -> list[str]:
        """当前熔断端点 id 列表：访问触发既有冷却→半开自动判定，只返回仍为熔断的。"""
        return [
            endpoint_id
            for endpoint_id, health in self._endpoints.items()
            if health.status is HealthStatus.CIRCUIT_OPEN
        ]

    def snapshot(self) -> list[dict]:
        """全端点快照：状态/健康分/p50_ttft/探测元数据（供 /health/providers）。"""
        return [
            {
                "endpoint": endpoint_id,
                "status": health.status.value,
                "score": health.score,
                "p50_ttft_ms": health.p50_ttft_ms,
                "last_probe_at": health.last_probe_at,
                "last_probe_ok": health.last_probe_ok,
            }
            for endpoint_id, health in sorted(self._endpoints.items())
        ]
