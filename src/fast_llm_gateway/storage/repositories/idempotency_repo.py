"""幂等持久化：idempotency_keys 表的 PostgreSQL 实现（与内存版同一异步协议）。

并发语义：
- INSERT 抢唯一键成功 = owner 执行；
- 唯一冲突 = 非 owner：同指纹轮询等待 owner 行变 completed 后重放 response；
  owner 行变 failed → 删除旧行重新抢键（失败释放重试）；异指纹 → 409；
- 读取时惰性清理本键过期行（TTL 24h）。
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from ...api.idempotency import IdempotencyRecord
from ...domain.errors import DomainError, ErrorCode, Layer, Stage
from ..models import IdempotencyKey


def _utcnow() -> datetime:
    """当前 UTC 时间（tz-aware）。"""
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    """归一化为 tz-aware UTC（SQLite 读出可能为 naive，按 UTC 解释）。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class PgIdempotencyStore:
    """幂等存储：PostgreSQL 版；check/complete/fail 与内存版同一异步协议。"""

    _TTL = timedelta(hours=24)      # 幂等键保留期
    _POLL_INTERVAL = 0.05           # 非 owner 轮询间隔（秒）
    _WAIT_TIMEOUT = 60.0            # 等待 owner 完成的超时（秒）

    def __init__(self, session_factory) -> None:  # type: ignore[no-untyped-def]
        """以异步会话工厂初始化。"""
        self._session_factory = session_factory

    async def check(self, key: str, fingerprint: str, stream: bool) -> tuple[IdempotencyRecord, bool]:
        """检查幂等键，返回 (记录, 是否 owner)。

        流式拒绝 / 同键异指纹 409 / 已完成重放 / 失败释放重试 / 在途轮询等待 / 新键注册。
        """
        if stream:
            raise DomainError(
                ErrorCode.IDEMPOTENCY_STREAM_UNSUPPORTED,
                "Idempotency-Key is not supported for streaming requests.",
                layer=Layer.REQUEST,
                stage=Stage.VALIDATE,
            )
        await self._purge_expired(key)  # 惰性清理本键过期行
        if await self._try_insert(key, fingerprint):
            return IdempotencyRecord(key=key, fingerprint=fingerprint), True
        row = await self._load(key)
        assert row is not None  # 插入冲突后行必存在
        if row.fingerprint != fingerprint:
            raise DomainError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Idempotency-Key reused with a different request payload.",
                layer=Layer.REQUEST,
                stage=Stage.VALIDATE,
                detail={"key": key},  # 键值只进内部不外发
            )
        if row.status == "completed":
            return self._to_record(row), False
        if row.status == "failed":
            await self._delete(key)  # 失败释放：删旧行后重新抢键
            return await self.check(key, fingerprint, stream)
        # in_flight：轮询等待 owner 完成
        deadline = time.monotonic() + self._WAIT_TIMEOUT
        while time.monotonic() < deadline:
            await asyncio.sleep(self._POLL_INTERVAL)
            row = await self._load(key)
            if row is None:  # owner 行被清理：重新抢键
                return await self.check(key, fingerprint, stream)
            if row.status == "completed":
                return self._to_record(row), False
            if row.status == "failed":
                await self._delete(key)
                return await self.check(key, fingerprint, stream)
        raise DomainError(
            ErrorCode.INTERNAL,
            "Timed out waiting for the in-flight request with the same Idempotency-Key.",
            layer=Layer.REQUEST,
            detail={"key": key},
        )

    async def complete(
        self,
        record: IdempotencyRecord,
        response: dict,
        provider_request_id: str | None,
    ) -> None:
        """标记完成并写入响应（供重放）。"""
        async with self._session_factory() as session:
            row = await session.scalar(
                select(IdempotencyKey).where(IdempotencyKey.key == record.key)
            )
            if row is not None:
                row.status = "completed"
                row.response = response
                row.provider_request_id = provider_request_id
                await session.commit()

    async def fail(self, record: IdempotencyRecord) -> None:
        """标记失败（后续同键请求释放重试）。"""
        async with self._session_factory() as session:
            row = await session.scalar(
                select(IdempotencyKey).where(IdempotencyKey.key == record.key)
            )
            if row is not None:
                row.status = "failed"
                await session.commit()

    async def _try_insert(self, key: str, fingerprint: str) -> bool:
        """抢唯一键：插入成功返回 True，唯一冲突返回 False。"""
        async with self._session_factory() as session:
            session.add(IdempotencyKey(
                key=key,
                fingerprint=fingerprint,
                status="in_flight",
                expires_at=_utcnow() + self._TTL,
            ))
            try:
                await session.commit()
                return True
            except IntegrityError:
                return False  # 唯一冲突：已有同键记录

    async def _load(self, key: str) -> IdempotencyKey | None:
        """按键读取行。"""
        async with self._session_factory() as session:
            return await session.scalar(select(IdempotencyKey).where(IdempotencyKey.key == key))

    async def _delete(self, key: str) -> None:
        """按键删除行。"""
        async with self._session_factory() as session:
            await session.execute(delete(IdempotencyKey).where(IdempotencyKey.key == key))
            await session.commit()

    async def _purge_expired(self, key: str) -> None:
        """惰性清理：删除本键的过期行。"""
        async with self._session_factory() as session:
            await session.execute(
                delete(IdempotencyKey).where(
                    IdempotencyKey.key == key,
                    IdempotencyKey.expires_at < _utcnow(),
                )
            )
            await session.commit()

    def _to_record(self, row: IdempotencyKey) -> IdempotencyRecord:
        """数据行 → 领域记录（重放用）。"""
        return IdempotencyRecord(
            key=row.key,
            fingerprint=row.fingerprint,
            status=row.status,
            response=row.response,
            provider_request_id=row.provider_request_id,
        )
