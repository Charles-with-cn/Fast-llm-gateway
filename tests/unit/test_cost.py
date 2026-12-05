"""成本核算单元测试：按日取价、缓存单独计价、无价不阻塞与价格版本冻结。"""
from __future__ import annotations

from datetime import date

from fast_llm_gateway.audit.cost import compute_cost, select_price
from fast_llm_gateway.core.config import PriceEntry
from fast_llm_gateway.domain.messages import Usage

_PRICES = [
    PriceEntry(effective_from=date(2025, 1, 1), input_per_1m=1.0, output_per_1m=2.0, cached_input_per_1m=0.25),
    PriceEntry(effective_from=date(2026, 1, 1), input_per_1m=0.5, output_per_1m=1.0),
]


def test_price_selected_by_date():
    """验证按调用日期选取生效价格条目。"""
    assert select_price(_PRICES, date(2025, 6, 1)).effective_from == date(2025, 1, 1)  # type: ignore[union-attr]
    assert select_price(_PRICES, date(2026, 2, 1)).effective_from == date(2026, 1, 1)  # type: ignore[union-attr]
    assert select_price(_PRICES, date(2024, 1, 1)) is None  # 早于全部价格条目


def test_cached_tokens_priced_separately():
    """验证缓存命中 token 单独计价。"""
    usage = Usage(prompt_tokens=1000, completion_tokens=500, total_tokens=1500, cached_tokens=200)
    cost = compute_cost(usage, _PRICES[:1], date(2025, 6, 1))
    assert cost is not None
    assert abs(cost.input_cost - 800 / 1_000_000 * 1.0) < 1e-12      # 常规输入 800
    assert abs(cost.cached_cost - 200 / 1_000_000 * 0.25) < 1e-12    # 缓存 200 单独价
    assert abs(cost.output_cost - 500 / 1_000_000 * 2.0) < 1e-12
    assert abs(cost.total_cost - (cost.input_cost + cost.cached_cost + cost.output_cost)) < 1e-12


def test_no_price_returns_none():
    """验证无价格表返回 None 不阻塞。"""
    usage = Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    assert compute_cost(usage, [], date(2025, 6, 1)) is None
    assert compute_cost(None, _PRICES, date(2025, 6, 1)) is None


def test_price_version_recorded():
    """验证结果携带 price_version（effective_from）。"""
    usage = Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    cost = compute_cost(usage, _PRICES, date(2026, 3, 1))
    assert cost is not None
    assert cost.price_version == "2026-01-01"
