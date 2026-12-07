"""TPM 守门与对账测试：模型独立滑动窗口限流、usage 对账回填、引擎估算/对账接线、租户 RPM 懒式热更新。"""
from __future__ import annotations

import pytest

from fast_llm_gateway.core.config import LimitsCfg, ModelLimitCfg
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.middleware.rate_limit import AdmissionControl, TokenBucket

from fakes.adapter import ok_events


def _admission(tpm: int = 100) -> AdmissionControl:
    """构造仅配单别名 TPM 的许可控制器。"""
    return AdmissionControl(LimitsCfg(model={"agent-x": ModelLimitCfg(tpm=tpm)}))


def test_tpm_third_acquire_rejected():
    """验证 TPM 窗口累计超限：40/40/40 第三次 acquire 抛 CONCURRENCY_LIMIT 且 detail.layer_hit=model_tpm。"""
    admission = _admission(tpm=100)
    admission.acquire("t", "agent-x", estimated_tokens=40, call_id="c1")
    admission.acquire("t", "agent-x", estimated_tokens=40, call_id="c2")
    with pytest.raises(DomainError) as exc_info:
        admission.acquire("t", "agent-x", estimated_tokens=40, call_id="c3")
    assert exc_info.value.code is ErrorCode.CONCURRENCY_LIMIT
    assert exc_info.value.detail["layer_hit"] == "model_tpm"


def test_tpm_per_alias_isolated():
    """验证模型独立限流：别名 A 撞 TPM 后，别名 B 正常 acquire。"""
    admission = AdmissionControl(LimitsCfg(model={
        "agent-a": ModelLimitCfg(tpm=50),
        "agent-b": ModelLimitCfg(tpm=50),
    }))
    admission.acquire("t", "agent-a", estimated_tokens=50, call_id="a1")
    with pytest.raises(DomainError):
        admission.acquire("t", "agent-a", estimated_tokens=1, call_id="a2")
    admission.acquire("t", "agent-b", estimated_tokens=50, call_id="b1")  # B 不受影响


def test_tpm_window_slides(monkeypatch):
    """验证 60s 滑动窗口：时间推进 61s 后旧记录滑出，可再 acquire。"""
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        "fast_llm_gateway.middleware.rate_limit.time.monotonic", lambda: clock["now"]
    )
    admission = _admission(tpm=100)
    admission.acquire("t", "agent-x", estimated_tokens=100, call_id="c1")
    with pytest.raises(DomainError):
        admission.acquire("t", "agent-x", estimated_tokens=1, call_id="c2")
    clock["now"] += 61.0
    admission.acquire("t", "agent-x", estimated_tokens=100, call_id="c3")  # 窗口滑出后放行


def test_reconcile_tpm_replaces_estimate():
    """验证 TPM 对账：usage 到达后以实际值替换估算记录；未知 call_id/别名静默跳过。"""
    admission = _admission(tpm=1000)
    admission.acquire("t", "agent-x", estimated_tokens=100, call_id="c1")
    admission.reconcile_tpm("agent-x", "c1", 40)
    window = admission._tpm_windows["agent-x"]
    assert window == [(window[0][0], "c1", 40)]
    admission.reconcile_tpm("agent-x", "ghost", 999)  # 未知 call_id 静默跳过
    admission.reconcile_tpm("agent-y", "c1", 1)       # 未知别名静默跳过
    assert window == [(window[0][0], "c1", 40)]


async def test_engine_wires_estimate_and_reconcile(make_engine, make_entry, chat_req, no_real_wait, monkeypatch):
    """验证引擎接线：_run 以非零 estimated_tokens 调 acquire，UsageEvent 触发 reconcile_tpm 传 total_tokens。"""
    engine, _repo, _ = make_engine([make_entry("fake-a/model-x", [ok_events(text="hello")])])
    acquire_kwargs: dict = {}
    original_acquire = engine._admission.acquire

    def spy_acquire(*args, **kwargs):  # type: ignore[no-untyped-def]
        """acquire 探针：记录 kwargs 后委托原实现。"""
        acquire_kwargs.update(kwargs)
        return original_acquire(*args, **kwargs)

    reconciles: list[tuple] = []
    original_reconcile = engine._admission.reconcile_tpm

    def spy_reconcile(alias, call_id, actual):  # type: ignore[no-untyped-def]
        """reconcile_tpm 探针：记录入参后委托原实现。"""
        reconciles.append((alias, call_id, actual))
        return original_reconcile(alias, call_id, actual)

    monkeypatch.setattr(engine._admission, "acquire", spy_acquire)
    monkeypatch.setattr(engine._admission, "reconcile_tpm", spy_reconcile)
    await engine.chat(chat_req)
    assert acquire_kwargs["estimated_tokens"] > 0
    assert acquire_kwargs["call_id"] == chat_req.request_id
    assert reconciles == [("agent-fast", chat_req.request_id, 15)]  # ok_events 总用量 15


def test_tenant_rpm_lazy_hot_update():
    """验证 RPM 懒式热更新：覆盖值变更时原地更新速率/容量，令牌钳制不清零；改回同理生效。"""
    bucket = TokenBucket(60)
    assert bucket.rate_per_minute == 60
    bucket.try_acquire()  # 消耗 1 令牌，验证更新后不清零
    bucket.update_rate(1000)
    assert bucket.rate_per_minute == 1000
    assert bucket._capacity == 1000.0
    assert 58.0 < bucket._tokens <= 59.0  # 令牌保留（钳制上限内），未清零
    bucket.update_rate(60)
    assert bucket.rate_per_minute == 60
    assert bucket._tokens <= 60.0  # 钳制到新容量

    # acquire 路径联动：DB 覆盖变更在下个请求生效
    admission = AdmissionControl(LimitsCfg())
    admission.acquire("tenant-1", "agent-x", tenant_rpm=None)      # 默认 60 建桶
    admission.acquire("tenant-1", "agent-x", tenant_rpm=1000)      # 覆盖变更 → 懒式更新
    bucket_after, _ = admission._tenants["tenant-1"]
    assert bucket_after.rate_per_minute == 1000
    admission.acquire("tenant-1", "agent-x", tenant_rpm=None)      # 覆盖撤销 → 回到默认
    assert bucket_after.rate_per_minute == 60


def test_tenant_rpm_unchanged_no_update(monkeypatch):
    """验证 RPM 未变更：连续 acquire 不触发 update（桶对象同一、令牌按原速率消耗补充、无重建）。"""
    update_calls: list[int] = []
    original_update = TokenBucket.update_rate

    def spy_update(self, new_rpm):  # type: ignore[no-untyped-def]
        """update_rate 探针：记录调用后委托原实现。"""
        update_calls.append(new_rpm)
        return original_update(self, new_rpm)

    monkeypatch.setattr(TokenBucket, "update_rate", spy_update)
    admission = AdmissionControl(LimitsCfg())
    admission.acquire("tenant-1", "agent-x")
    bucket_before, _ = admission._tenants["tenant-1"]
    admission.acquire("tenant-1", "agent-x")
    admission.acquire("tenant-1", "agent-x")
    bucket_after, _ = admission._tenants["tenant-1"]
    assert bucket_before is bucket_after  # 桶对象同一，无重建
    assert update_calls == []             # RPM 未变更：零次 update
    assert bucket_after._tokens < 60.0    # 令牌按原速率正常消耗
