"""幂等性单元测试：重放、冲突、流式拒绝、single-flight 与失败释放。"""
from __future__ import annotations

import asyncio

import pytest

from fast_llm_gateway.api.idempotency import IdempotencyStore, request_fingerprint
from fast_llm_gateway.domain.errors import DomainError, ErrorCode


def _fp(payload: dict) -> str:
    """计算测试请求体指纹。"""
    return request_fingerprint(payload)


async def test_replay_completed():
    """验证同键同指纹已完成时重放响应。"""
    store = IdempotencyStore()
    record, is_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert is_owner is True
    await store.complete(record, {"id": "resp-1"}, provider_request_id=None)
    replay, replay_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert replay is record
    assert replay_owner is False
    assert replay.status == "completed"
    assert replay.response == {"id": "resp-1"}


async def test_conflict_409():
    """验证同键异指纹抛 IDEMPOTENCY_CONFLICT。"""
    store = IdempotencyStore()
    await store.check("k1", _fp({"a": 1}), stream=False)
    with pytest.raises(DomainError) as exc_info:
        await store.check("k1", _fp({"a": 2}), stream=False)
    assert exc_info.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


async def test_stream_key_rejected():
    """验证流式请求带键抛 IDEMPOTENCY_STREAM_UNSUPPORTED。"""
    store = IdempotencyStore()
    with pytest.raises(DomainError) as exc_info:
        await store.check("k1", _fp({"a": 1}), stream=True)
    assert exc_info.value.code is ErrorCode.IDEMPOTENCY_STREAM_UNSUPPORTED


async def test_single_flight_waits():
    """验证在途同键请求等待并拿到同一结果。"""
    store = IdempotencyStore()
    record, is_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert is_owner is True
    follower, follower_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert follower is record and follower_owner is False
    assert follower.waiter is not None

    async def wait_result():  # type: ignore[no-untyped-def]
        return await follower.waiter

    task = asyncio.create_task(wait_result())
    await asyncio.sleep(0)  # 让等待者挂起
    await store.complete(record, {"id": "resp-1"}, provider_request_id=None)
    assert await task == {"id": "resp-1"}


async def test_fail_releases_waiter():
    """验证失败时等待者被释放（异常传播）。"""
    store = IdempotencyStore()
    record, _owner = await store.check("k1", _fp({"a": 1}), stream=False)
    follower, _ = await store.check("k1", _fp({"a": 1}), stream=False)
    await store.fail(record)
    assert record.status == "failed"
    assert follower.waiter is not None and follower.waiter.done()
    with pytest.raises(DomainError):
        follower.waiter.result()
