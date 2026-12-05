"""PG 幂等存储测试：与内存版同协议——重放/409/single-flight/失败释放/TTL 惰性清理。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from fast_llm_gateway.api.idempotency import request_fingerprint
from fast_llm_gateway.domain.errors import DomainError, ErrorCode
from fast_llm_gateway.storage.models import IdempotencyKey
from fast_llm_gateway.storage.repositories.idempotency_repo import PgIdempotencyStore


def _fp(payload: dict) -> str:
    """计算测试请求体指纹。"""
    return request_fingerprint(payload)


async def test_replay_completed(session_factory):
    """验证同键同指纹已完成时重放响应（is_owner=False）。"""
    store = PgIdempotencyStore(session_factory)
    record, is_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert is_owner is True
    await store.complete(record, {"id": "resp-1"}, provider_request_id="upstream-1")
    replay, replay_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert replay_owner is False
    assert replay.status == "completed"
    assert replay.response == {"id": "resp-1"}
    assert replay.provider_request_id == "upstream-1"


async def test_conflict_409(session_factory):
    """验证同键异指纹抛 IDEMPOTENCY_CONFLICT。"""
    store = PgIdempotencyStore(session_factory)
    await store.check("k1", _fp({"a": 1}), stream=False)
    with pytest.raises(DomainError) as exc_info:
        await store.check("k1", _fp({"a": 2}), stream=False)
    assert exc_info.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


async def test_stream_key_rejected(session_factory):
    """验证流式请求带键抛 IDEMPOTENCY_STREAM_UNSUPPORTED。"""
    store = PgIdempotencyStore(session_factory)
    with pytest.raises(DomainError) as exc_info:
        await store.check("k1", _fp({"a": 1}), stream=True)
    assert exc_info.value.code is ErrorCode.IDEMPOTENCY_STREAM_UNSUPPORTED


async def test_single_flight_waits_for_owner(session_factory):
    """验证在途同键：非 owner 轮询等待，owner 完成后重放同一响应。"""
    store = PgIdempotencyStore(session_factory)
    record, is_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert is_owner is True

    async def owner_complete():  # type: ignore[no-untyped-def]
        """模拟 owner 完成请求。"""
        await asyncio.sleep(0.15)
        await store.complete(record, {"id": "resp-1"}, provider_request_id=None)

    task = asyncio.create_task(owner_complete())
    follower, follower_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    await task
    assert follower_owner is False
    assert follower.status == "completed"
    assert follower.response == {"id": "resp-1"}


async def test_failed_releases_retry(session_factory):
    """验证失败释放：owner 行变 failed 后同键请求删旧行重新成为 owner。"""
    store = PgIdempotencyStore(session_factory)
    record, _ = await store.check("k1", _fp({"a": 1}), stream=False)
    await store.fail(record)
    retry, retry_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert retry_owner is True  # 重新抢键成功


async def test_expired_lazy_cleanup(session_factory):
    """验证过期行读取时惰性清理：过期键按新键处理。"""
    store = PgIdempotencyStore(session_factory)
    record, _ = await store.check("k1", _fp({"a": 1}), stream=False)
    async with session_factory() as session:
        await session.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.key == "k1")
            .values(expires_at=datetime.now(timezone.utc) - timedelta(hours=1))
        )
        await session.commit()
    again, again_owner = await store.check("k1", _fp({"a": 1}), stream=False)
    assert again_owner is True  # 过期行已清理，按新键注册
