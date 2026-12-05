"""幂等性：Idempotency-Key 去重。

仅非流式；同键异指纹 409；在途 single-flight。
不假设供应商幂等：provider_request_id 落库供事后对账。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field

from ..domain.errors import DomainError, ErrorCode, Layer, Stage


def request_fingerprint(body: dict) -> str:
    """请求指纹：规范化请求体的确定性哈希。"""
    normalized = json.dumps(body, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass
class IdempotencyRecord:
    """幂等记录：同键请求的状态与重放数据。"""

    key: str                                        # 幂等键
    fingerprint: str                                # 请求指纹
    status: str = "in_flight"                       # in_flight / completed / failed
    response: dict | None = None                    # 已完成响应，重放用
    provider_request_id: str | None = None          # 供应商对账 ID
    waiter: asyncio.Future | None = None            # single-flight 等待句柄（非 owner 到达时创建，需运行中事件循环）


class IdempotencyStore:
    """幂等存储：内存版（单实例）；DATABASE_URL 配置时由 PgIdempotencyStore 替换（同一异步协议）。"""

    def __init__(self) -> None:
        """初始化空记录表。"""
        self._records: dict[str, IdempotencyRecord] = {}

    async def check(self, key: str, fingerprint: str, stream: bool) -> tuple[IdempotencyRecord, bool]:
        """检查幂等键，返回 (记录, 是否本次新建)。

        流式拒绝 / 同键异指纹 409 / 同键返回已有记录（is_owner=False）/ 新键注册（is_owner=True）。
        """
        if stream:
            raise DomainError(
                ErrorCode.IDEMPOTENCY_STREAM_UNSUPPORTED,
                "Idempotency-Key is not supported for streaming requests.",
                layer=Layer.REQUEST,
                stage=Stage.VALIDATE,
            )
        existing = self._records.get(key)
        if existing is not None:
            if existing.fingerprint != fingerprint:
                raise DomainError(
                    ErrorCode.IDEMPOTENCY_CONFLICT,
                    "Idempotency-Key reused with a different request payload.",
                    layer=Layer.REQUEST,
                    stage=Stage.VALIDATE,
                    detail={"key": key},  # 键值只进内部不外发
                )
            # 在途同键：为非 owner 等待者创建 single-flight 句柄
            if existing.status == "in_flight" and existing.waiter is None:
                existing.waiter = asyncio.get_running_loop().create_future()
            return existing, False
        record = IdempotencyRecord(key=key, fingerprint=fingerprint)
        self._records[key] = record
        return record, True

    async def complete(
        self,
        record: IdempotencyRecord,
        response: dict,
        provider_request_id: str | None,
    ) -> None:
        """标记完成并唤醒 single-flight 等待者。"""
        record.status = "completed"
        record.response = response
        record.provider_request_id = provider_request_id
        if record.waiter is not None and not record.waiter.done():
            record.waiter.set_result(response)

    async def fail(self, record: IdempotencyRecord) -> None:
        """标记失败并唤醒等待者（异常传播）。"""
        record.status = "failed"
        if record.waiter is not None and not record.waiter.done():
            record.waiter.set_exception(
                DomainError(
                    ErrorCode.INTERNAL,
                    "The in-flight request with the same Idempotency-Key failed.",
                    layer=Layer.REQUEST,
                )
            )
