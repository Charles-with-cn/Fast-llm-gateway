"""许可控制（Admission Control）：四层限制，获取失败立即 429，不排队等待。

并发槽生命周期 = 整个调用（含流式全程）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..core.config import LimitsCfg
from ..domain.errors import DomainError, ErrorCode, Layer, Stage


class _Counter:
    """自管并发计数器：提供真正的非阻塞 try_acquire（asyncio.Semaphore 无非阻塞 API）。"""

    def __init__(self, limit: int) -> None:
        """以并发上限初始化计数器。"""
        self._limit = limit
        self._held = 0

    def try_acquire(self) -> bool:
        """非阻塞获取一个并发槽：达到上限拒绝返回 False。"""
        if self._held >= self._limit:
            return False
        self._held += 1
        return True

    def release(self) -> None:
        """释放一个并发槽，下限保护为 0。"""
        self._held = max(0, self._held - 1)


class TokenBucket:
    """令牌桶：每租户 QPS 限制。"""

    def __init__(self, rate_per_minute: int) -> None:
        """以每分钟速率初始化：容量=速率，按时间匀速补充。"""
        self._rate_per_second = rate_per_minute / 60
        self._capacity = float(rate_per_minute)
        self._tokens = self._capacity
        self._updated_at = time.monotonic()

    def try_acquire(self) -> bool:
        """非阻塞取一个令牌：按经过时间补充，不足返回 False 不等待。"""
        now = time.monotonic()
        elapsed = now - self._updated_at
        self._updated_at = now
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate_per_second)
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True

    @property
    def rate_per_minute(self) -> int:
        """当前速率（RPM）：懒式热更新的比对依据。"""
        return int(self._capacity)  # 容量=速率

    def update_rate(self, new_rpm: int) -> None:
        """原地更新速率：补充速率与容量同步调整，令牌数钳制到新容量（不清零、不换桶）。"""
        self._rate_per_second = new_rpm / 60
        self._capacity = float(new_rpm)
        self._tokens = min(self._tokens, self._capacity)


@dataclass
class AdmissionSlot:
    """许可槽：持有全部已获取资源，release 一次性释放。"""

    _release_callbacks: list = field(default_factory=list)  # 释放回调（按获取逆序执行）

    def release(self) -> None:
        """释放全部已获取资源，幂等。"""
        for callback in self._release_callbacks:
            callback()
        self._release_callbacks.clear()


class AdmissionControl:
    """四层许可控制：全局并发 → 租户桶+租户并发 → 供应商并发 → 模型 TPM。"""

    _TPM_WINDOW_SECONDS = 60.0  # TPM 滑动窗口长度

    def __init__(self, cfg: LimitsCfg) -> None:
        """以限额配置初始化各层资源。"""
        self._cfg = cfg
        self._global = _Counter(cfg.global_concurrency)
        self._providers: dict[str, _Counter] = {}
        self._tenants: dict[str, tuple[TokenBucket, _Counter]] = {}
        self._tpm_windows: dict[str, list[tuple[float, str, int]]] = {}  # 别名 → [(时间戳, call_id, token)]

    def acquire(
        self,
        tenant_key: str,
        alias: str,
        provider: str | None = None,
        estimated_tokens: int = 0,
        tenant_rpm: int | None = None,
        call_id: str = "",                     # TPM 对账定位键（usage 到达后 reconcile_tpm 按此回填实际值）
    ) -> AdmissionSlot:
        """四层依次获取许可；任一层失败回滚已持有层并抛 CONCURRENCY_LIMIT（stage=queue）。

        tenant_rpm：每 Key 的 RPM 覆盖（api_keys.rate_limit），None 用租户默认配置；
        覆盖值变更时桶速率懒式热更新，下个请求即生效无需重启。
        """
        callbacks: list = []

        # ① 全局并发槽
        if not self._global.try_acquire():
            raise self._limit_error("global")
        callbacks.append(self._global.release)

        # ② 租户令牌桶 + 租户并发
        bucket, tenant_counter = self._tenants.setdefault(
            tenant_key,
            (TokenBucket(tenant_rpm or self._cfg.tenant.rpm), _Counter(self._cfg.tenant.concurrency)),
        )
        # RPM 懒式热更新：DB 覆盖值（api_keys.rate_limit）变更时原地更新桶速率，
        # 下个请求即生效无需重启；新鲜度由鉴权每请求查库保证（限流器不碰 DB）
        effective_rpm = tenant_rpm or self._cfg.tenant.rpm
        if bucket.rate_per_minute != effective_rpm:
            bucket.update_rate(effective_rpm)
        if not bucket.try_acquire():
            self._rollback(callbacks)
            raise self._limit_error("tenant_rpm")
        if not tenant_counter.try_acquire():
            self._rollback(callbacks)
            raise self._limit_error("tenant_concurrency")
        callbacks.append(tenant_counter.release)

        # ③ 供应商并发（provider 非 None 时）
        if provider is not None:
            provider_slot = self.acquire_provider(provider)
            callbacks.extend(provider_slot._release_callbacks)

        # ④ 模型 TPM：60s 滑动窗口累计估算 token（usage 到达后 reconcile_tpm 按 call_id 对账）
        model_limit = self._cfg.model.get(alias)
        if model_limit is not None:
            window = self._tpm_windows.setdefault(alias, [])
            now = time.monotonic()
            # 剔除 60s 前记录，保持窗口滑动
            cutoff = now - self._TPM_WINDOW_SECONDS
            window[:] = [(ts, cid, tokens) for ts, cid, tokens in window if ts >= cutoff]
            used = sum(tokens for _, _, tokens in window)
            if used + estimated_tokens > model_limit.tpm:
                self._rollback(callbacks)
                raise self._limit_error("model_tpm")
            window.append((now, call_id, estimated_tokens))

        return AdmissionSlot(_release_callbacks=list(reversed(callbacks)))  # 回调按获取逆序

    def reconcile_tpm(self, alias: str, call_id: str, actual_tokens: int) -> None:
        """TPM 对账：usage 到达后以实际值替换该笔估算记录；记录已滑出窗口时静默跳过。"""
        window = self._tpm_windows.get(alias)
        if not window:
            return
        for index, (ts, cid, _) in enumerate(window):
            if cid == call_id:
                window[index] = (ts, cid, actual_tokens)
                return

    def acquire_provider(self, provider: str) -> AdmissionSlot:
        """仅获取供应商并发槽：供 fallback 重试循环按尝试粒度使用。

        与 acquire 的区别：不重复计数全局/租户/TPM 层——那些层由外层槽全程持有，
        内层按尝试只增减供应商维度，避免一次调用重复占用全局与租户配额。
        """
        provider_limit = self._cfg.provider.get(provider)
        provider_counter = self._providers.setdefault(
            provider, _Counter(provider_limit.concurrency if provider_limit else 50)
        )
        if not provider_counter.try_acquire():
            raise self._limit_error("provider_concurrency")
        return AdmissionSlot(_release_callbacks=[provider_counter.release])

    def _rollback(self, callbacks: list) -> None:
        """回滚已持有的层：按获取逆序释放。"""
        for callback in reversed(callbacks):
            callback()

    def _limit_error(self, layer_hit: str) -> DomainError:
        """构造限流错误：客户端只见最小信息，命中层只进内部审计。"""
        return DomainError(
            ErrorCode.CONCURRENCY_LIMIT,
            f"Concurrency limit exceeded: {layer_hit}.",
            layer=Layer.REQUEST,
            stage=Stage.QUEUE,
            retry_after=1.0,
            detail={"layer_hit": layer_hit},  # 命中层只进内部审计，客户端只见最小信息
        )
