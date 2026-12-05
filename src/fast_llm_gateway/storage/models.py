"""存储模型：call_records / call_attempts / route_decisions / api_keys 四张表。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """声明式基类：全部存储模型的元数据载体。"""


# 自增主键类型：PG 用 BIGINT；SQLite 变体为 INTEGER（rowid 别名，自增生效，供离线测试）
_BigIntPK = BigInteger().with_variant(Integer, "sqlite")


class CallRecord(Base):
    """调用 Trace 表：一次端到端调用的九维度记录。"""

    __tablename__ = "call_records"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    call_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)   # 网关生成
    run_id: Mapped[str | None] = mapped_column(String(64), index=True)          # Harness 透传，只记录不解释
    step_id: Mapped[str | None] = mapped_column(String(64))
    requested_model: Mapped[str] = mapped_column(String(128), index=True)       # 逻辑别名
    provider: Mapped[str | None] = mapped_column(String(64))
    resolved_model: Mapped[str | None] = mapped_column(String(192))             # {provider}/{upstream_model}
    prompt_name: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    prompt_hash: Mapped[str | None] = mapped_column(String(32))
    usage: Mapped[dict | None] = mapped_column(JSON)                            # 用量快照
    latency_breakdown: Mapped[dict | None] = mapped_column(JSON)                # 六层分解
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    fallback_chain: Mapped[list | None] = mapped_column(JSON)                   # fallback 轨迹
    finish_reason: Mapped[str | None] = mapped_column(String(32))
    terminal_state: Mapped[str] = mapped_column(String(16))                     # completed/failed/cancelled
    output_validation: Mapped[str] = mapped_column(String(16), default="skipped")
    error_code: Mapped[str | None] = mapped_column(String(64), index=True)
    error_http_status: Mapped[int | None] = mapped_column(Integer)
    provider_request_id: Mapped[str | None] = mapped_column(String(128))        # 上游请求 ID（对账用）
    cost: Mapped[dict | None] = mapped_column(JSON)                             # CostBreakdown + price_version，写入时冻结
    content: Mapped[str | None] = mapped_column(Text)                           # 已按敏感策略处理
    # 语义规则集引用（"name@version#hash"）：回答"当时按哪版规则判的"。未配置规则校验时为 None。
    semantic_ruleset: Mapped[str | None] = mapped_column(String(128))
    # L4 业务规则违规摘要（JSON：[{rule_id, type, summary}]）：只记违规明细，不含完整 Prompt/响应原文。无违规为 None。
    semantic_violations: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CallAttempt(Base):
    """调用尝试表：一次调用内每次端点尝试的明细（含重试与修复关联）。"""

    __tablename__ = "call_attempts"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    call_id: Mapped[str] = mapped_column(String(64), index=True)
    attempt_no: Mapped[int] = mapped_column(Integer)                            # 尝试序号
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    layer_failed: Mapped[str | None] = mapped_column(String(16))                # 失败层级（L1~L4）
    error_code: Mapped[str | None] = mapped_column(String(64))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    parent_attempt_id: Mapped[int | None] = mapped_column(BigInteger)           # 修复调用关联原调用
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class RouteDecisionRecord(Base):
    """路由决策表：Router 四步流水线的完整决策快照，Eval 的数据契约。"""

    __tablename__ = "route_decisions"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), index=True)
    logical_model: Mapped[str] = mapped_column(String(128), index=True)
    candidates: Mapped[list | None] = mapped_column(JSON)                       # 候选端点
    rejected: Mapped[list | None] = mapped_column(JSON)                         # 拒绝明细
    scores: Mapped[dict | None] = mapped_column(JSON)                           # 评分明细
    ordered: Mapped[list | None] = mapped_column(JSON)                          # 评分降序有效链
    policy_version: Mapped[str | None] = mapped_column(String(32))              # 配置哈希版本
    decided_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ApiKey(Base):
    """API 密钥表：网关侧调用方凭证（仅存哈希）。"""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    key_hash: Mapped[str] = mapped_column(String(128), unique=True)             # sha256 哈希，明文只在创建时返回一次
    name: Mapped[str | None] = mapped_column(String(128))
    rate_limit: Mapped[int] = mapped_column(Integer, default=60)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class IdempotencyKey(Base):
    """幂等键记录：TTL 24h，过期由清理任务删除。"""

    __tablename__ = "idempotency_keys"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(128), unique=True, index=True)   # 幂等键
    fingerprint: Mapped[str] = mapped_column(String(64))                     # 请求指纹 sha256
    status: Mapped[str] = mapped_column(String(16))                          # in_flight/completed/failed
    response: Mapped[dict | None] = mapped_column(JSON)                      # 已存响应（重放用）
    provider_request_id: Mapped[str | None] = mapped_column(String(128))     # 供应商对账
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))    # TTL 到期时间
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
