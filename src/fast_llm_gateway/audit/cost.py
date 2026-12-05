"""成本核算：按价格表与调用时间计算一次调用的成本分解。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..core.config import PriceEntry
from ..domain.messages import Usage


@dataclass
class CostBreakdown:
    """一次调用的成本分解（写入时冻结，随 Trace 持久化）。"""

    input_cost: float          # 常规输入成本
    output_cost: float         # 输出成本
    cached_cost: float         # 缓存命中输入成本（单独计价）
    total_cost: float          # 总成本
    price_version: str         # 价格版本标识（effective_from ISO 日期）


def select_price(prices: list[PriceEntry], at: date) -> PriceEntry | None:
    """按调用日期取 effective_from <= at 的最后一条，价格表已升序校验。"""
    selected: PriceEntry | None = None
    for entry in prices:
        if entry.effective_from <= at:
            selected = entry
        else:
            break  # 升序价格表：超过调用日期后即可终止扫描
    return selected


def compute_cost(usage: Usage | None, prices: list[PriceEntry], at: date) -> CostBreakdown | None:
    """按用量与价格表核算成本；无价格表或无用量返回 None，不阻塞请求链路。"""
    if usage is None or not prices:
        return None
    price = select_price(prices, at)
    if price is None:
        return None
    cached_price = price.cached_input_per_1m or price.input_per_1m
    regular_input = usage.prompt_tokens - usage.cached_tokens
    input_cost = regular_input / 1_000_000 * price.input_per_1m
    cached_cost = usage.cached_tokens / 1_000_000 * cached_price
    output_cost = usage.completion_tokens / 1_000_000 * price.output_per_1m
    return CostBreakdown(
        input_cost=input_cost,
        output_cost=output_cost,
        cached_cost=cached_cost,
        total_cost=input_cost + cached_cost + output_cost,
        price_version=price.effective_from.isoformat(),
    )
