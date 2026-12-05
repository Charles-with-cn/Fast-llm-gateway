"""许可控制单元测试：全局/租户/供应商/TPM 四层限制与释放语义。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.core.config import LimitsCfg, ModelLimitCfg, ProviderLimitCfg, TenantLimitCfg
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.middleware.rate_limit import AdmissionControl


def test_global_limit():
    """验证全局并发满拒绝 CONCURRENCY_LIMIT。"""
    admission = AdmissionControl(LimitsCfg(global_concurrency=1))
    slot = admission.acquire("t1", "agent-fast")
    with pytest.raises(DomainError) as exc_info:
        admission.acquire("t2", "agent-fast")
    assert exc_info.value.code is ErrorCode.CONCURRENCY_LIMIT
    assert exc_info.value.detail["layer_hit"] == "global"
    slot.release()


def test_tenant_rpm():
    """验证租户令牌桶耗尽拒绝。"""
    admission = AdmissionControl(LimitsCfg(tenant=TenantLimitCfg(rpm=1, concurrency=10)))
    admission.acquire("t1", "agent-fast")
    with pytest.raises(DomainError) as exc_info:
        admission.acquire("t1", "agent-fast")
    assert exc_info.value.detail["layer_hit"] == "tenant_rpm"


def test_provider_concurrency():
    """验证供应商并发槽满拒绝。"""
    admission = AdmissionControl(LimitsCfg(provider={"fake-a": ProviderLimitCfg(concurrency=1)}))
    admission.acquire("t1", "agent-fast", provider="fake-a")
    with pytest.raises(DomainError) as exc_info:
        admission.acquire("t2", "agent-fast", provider="fake-a")
    assert exc_info.value.detail["layer_hit"] == "provider_concurrency"


def test_model_tpm():
    """验证 TPM 滑动窗口超限拒绝。"""
    admission = AdmissionControl(LimitsCfg(model={"agent-fast": ModelLimitCfg(tpm=100)}))
    admission.acquire("t1", "agent-fast", estimated_tokens=60)
    with pytest.raises(DomainError) as exc_info:
        admission.acquire("t1", "agent-fast", estimated_tokens=60)
    assert exc_info.value.detail["layer_hit"] == "model_tpm"


def test_release_restores_capacity():
    """验证 release 后可再次获取且幂等。"""
    admission = AdmissionControl(LimitsCfg(global_concurrency=1))
    slot = admission.acquire("t1", "agent-fast")
    slot.release()
    slot.release()  # 幂等：重复释放不报错
    again = admission.acquire("t1", "agent-fast")
    again.release()


def test_provider_only_acquire_no_double_count():
    """验证 acquire_provider 不占用全局/租户配额（回归断言）。"""
    admission = AdmissionControl(
        LimitsCfg(global_concurrency=1, provider={"fake-a": ProviderLimitCfg(concurrency=10)})
    )
    slot = admission.acquire("t1", "agent-fast")  # 占满全局并发
    provider_slot = admission.acquire_provider("fake-a")  # 只取供应商槽，不触碰全局
    with pytest.raises(DomainError):
        admission.acquire("t2", "agent-fast")  # 全局已满仍拒绝
    provider_slot.release()
    slot.release()
