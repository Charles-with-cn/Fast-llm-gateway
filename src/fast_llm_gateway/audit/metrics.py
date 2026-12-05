"""Prometheus 指标出口：标签白名单硬约束，禁止高基数字段入标签（基数爆炸）。"""
from __future__ import annotations

from prometheus_client import Counter, Histogram

# 请求计数：status = success / error；error_code 仅稳定错误码（低基数）
REQUESTS = Counter(
    "gateway_requests_total",
    "调用次数（按别名/供应商/状态/错误码）",
    ["alias", "provider", "status", "error_code"],
)
# 首 token 延迟
TTFT = Histogram(
    "gateway_ttft_seconds",
    "首 token 延迟（秒）",
    ["alias", "provider"],
    buckets=(0.1, 0.25, 0.5, 1, 2, 5, 15),
)
# 总延迟
TOTAL_LATENCY = Histogram(
    "gateway_total_latency_seconds",
    "端到端总延迟（秒）",
    ["alias", "provider"],
    buckets=(0.5, 1, 2, 5, 10, 30, 60, 120),
)
# 成本累计（美元）
COST_USD = Counter(
    "gateway_cost_usd_total",
    "累计成本（USD）",
    ["alias", "provider"],
)


def observe_call(
    alias: str,
    provider: str,
    status: str,
    error_code: str,
    ttft_ms: float | None,
    total_ms: float | None,
    cost: float | None,
) -> None:
    """记录一次调用指标：标签只允许白名单字段（alias/provider/status/error_code）。"""
    REQUESTS.labels(alias=alias, provider=provider, status=status, error_code=error_code).inc()
    if ttft_ms is not None:
        TTFT.labels(alias=alias, provider=provider).observe(ttft_ms / 1000)
    if total_ms is not None:
        TOTAL_LATENCY.labels(alias=alias, provider=provider).observe(total_ms / 1000)
    if cost:
        COST_USD.labels(alias=alias, provider=provider).inc(cost)
