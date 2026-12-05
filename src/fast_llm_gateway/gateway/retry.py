"""重试策略：层白名单 + 退避计算 + 请求预算检查。重试只在首 chunk 发出前合法。"""
from __future__ import annotations

import time

from ..core.config import BudgetCfg, RetryCfg
from ..domain.errors import DomainError, Layer

# 配置层白名单 → 错误协议 Layer 映射
_LAYER_MAP = {"L1": Layer.TRANSPORT, "L2": Layer.PROVIDER}


class RequestBudget:
    """请求预算：以 monotonic 计时跟踪总时限消耗。"""

    def __init__(self, cfg: BudgetCfg) -> None:
        self._cfg = cfg
        self._started_at = time.monotonic()

    @property
    def remaining(self) -> float:
        """总预算剩余秒数，耗尽返回 0。"""
        return max(0.0, self._cfg.total_timeout - (time.monotonic() - self._started_at))

    def can_wait(self, delay: float) -> bool:
        """判断等待 delay 秒后重试是否仍在预算内，429 Retry-After 判定用。"""
        return self.remaining >= delay


class RetryExecutor:
    """重试执行器：判定是否重试并计算下次退避时长。"""

    def __init__(self, cfg: RetryCfg, budget: RequestBudget) -> None:
        self._cfg = cfg
        self._budget = budget

    def should_retry(self, err: DomainError, attempt: int) -> bool:
        """综合错误语义、层白名单、次数上限与预算，判定是否允许同端点重试。"""
        if not err.retryable:
            return False
        if attempt >= self._cfg.max_attempts:
            return False
        allowed_layers = {_LAYER_MAP[layer] for layer in self._cfg.retry_on}
        if err.layer not in allowed_layers:
            return False
        return self._budget.can_wait(self.next_delay(attempt, err))

    def next_delay(self, attempt: int, err: DomainError) -> float:
        """计算第 attempt 次失败后的退避秒数；429 尊重 Retry-After。"""
        if err.retry_after is not None:
            return err.retry_after  # 429 尊重 Retry-After
        if self._cfg.backoff == "fixed":
            return self._cfg.base_delay
        return self._cfg.base_delay * 2 ** (attempt - 1)
