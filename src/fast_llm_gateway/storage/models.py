"""存储模型：call_records / call_attempts / route_decisions / api_keys / idempotency_keys 五张表。

表与列均带数据库级中文注释（comment=），经 Alembic 迁移写入 DDL，DBA 工具可直接读取含义。
"""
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
    __table_args__ = {"comment": "调用审计主记录：每次调用的九维度 Trace（关联/路由/Prompt/用量/延迟/弹性/终态/错误/成本）"}

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    call_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, comment="调用唯一标识（网关生成）")
    run_id: Mapped[str | None] = mapped_column(String(64), index=True, comment="Harness 透传的 Run 关联标识，只记录不解释")
    step_id: Mapped[str | None] = mapped_column(String(64), comment="Harness 透传的 Step 关联标识，只记录不解释")
    requested_model: Mapped[str] = mapped_column(String(128), index=True, comment="请求的逻辑模型别名")
    provider: Mapped[str | None] = mapped_column(String(64), comment="实际命中的 Provider 名称")
    resolved_model: Mapped[str | None] = mapped_column(String(192), comment="实际命中的端点（{provider}/{upstream_model}）")
    prompt_name: Mapped[str | None] = mapped_column(String(128), comment="Prompt 模板名称（Prompt 模式调用时记录）")
    prompt_version: Mapped[str | None] = mapped_column(String(64), comment="Prompt 模板版本")
    prompt_hash: Mapped[str | None] = mapped_column(String(32), comment="Prompt Bundle 内容哈希（sha256 前 16 位）")
    usage: Mapped[dict | None] = mapped_column(JSON, comment="用量细目 JSON（prompt/completion/total/cached/reasoning tokens）")
    latency_breakdown: Mapped[dict | None] = mapped_column(JSON, comment="延迟分层 JSON（route/queue/headers/TTFT/total 等）")
    retry_count: Mapped[int] = mapped_column(Integer, default=0, comment="本端点内重试次数")
    fallback_chain: Mapped[list | None] = mapped_column(JSON, comment="fallback 轨迹（按尝试顺序的端点链）")
    finish_reason: Mapped[str | None] = mapped_column(String(32), comment="上游完成原因（stop/length/tool_calls 等）")
    terminal_state: Mapped[str] = mapped_column(String(16), comment="流终态三态：completed/failed/cancelled")
    output_validation: Mapped[str] = mapped_column(String(16), default="skipped", comment="输出校验结果：passed/failed/skipped")
    error_code: Mapped[str | None] = mapped_column(String(64), index=True, comment="失败错误码（统一错误词汇，成功为 NULL）")
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True, comment="失败根因结构明细 JSON（截断 1000）")
    error_http_status: Mapped[int | None] = mapped_column(Integer, comment="错误对外映射的 HTTP 状态码")
    provider_request_id: Mapped[str | None] = mapped_column(String(128), comment="上游请求 ID（与供应商对账用）")
    cost: Mapped[dict | None] = mapped_column(JSON, comment="冻结成本 JSON（分项金额 + price_version 价格版本）")
    content: Mapped[str | None] = mapped_column(Text, comment="输出内容（已按敏感数据策略采样/脱敏）")
    reasoning_content: Mapped[str | None] = mapped_column(Text, nullable=True, comment="思维链聚合内容（按审计敏感策略处理，none 档为 NULL）")
    semantic_ruleset: Mapped[str | None] = mapped_column(
        String(128),
        comment="语义规则集引用（name@version#hash）：当时按哪版规则判的；未配置规则校验为 NULL",
    )
    semantic_violations: Mapped[str | None] = mapped_column(
        Text,
        comment="L4 业务规则违规摘要 JSON（[{rule_id, type, summary}]）：只记明细不含原文；无违规为 NULL",
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), comment="记录创建时间")


class CallAttempt(Base):
    """调用尝试表：一次调用内每次端点尝试的明细（含重试与修复关联）。"""

    __tablename__ = "call_attempts"
    __table_args__ = {"comment": "单次尝试记录：重试/fallback/修复的每一跳一条，与真实调用次数一致"}

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    call_id: Mapped[str] = mapped_column(String(64), index=True, comment="所属调用标识（关联 call_records.call_id）")
    attempt_no: Mapped[int] = mapped_column(Integer, comment="尝试序号（fallback 链全局累计，从 1 起）")
    provider: Mapped[str | None] = mapped_column(String(64), comment="本跳 Provider 名称")
    model: Mapped[str | None] = mapped_column(String(128), comment="本跳上游模型")
    layer_failed: Mapped[str | None] = mapped_column(String(16), comment="失败层级（transport/provider/protocol/semantic；成功为 NULL）")
    error_code: Mapped[str | None] = mapped_column(String(64), comment="本跳错误码（成功为 NULL）")
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="失败根因短文本（截断 500）")
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True, comment="失败根因结构明细 JSON（截断 1000）")
    latency_ms: Mapped[int | None] = mapped_column(Integer, comment="本跳耗时（毫秒）")
    parent_attempt_id: Mapped[int | None] = mapped_column(BigInteger, comment="修复调用关联的原尝试 ID")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), comment="记录创建时间")


class RouteDecisionRecord(Base):
    """路由决策表：Router 四步流水线的完整决策快照，Eval 的数据契约。"""

    __tablename__ = "route_decisions"
    __table_args__ = {"comment": "路由决策记录：Eval 数据契约，每次决策的候选/拒绝/评分/胜者留痕"}

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    request_id: Mapped[str] = mapped_column(String(64), index=True, comment="请求标识（关联调用）")
    logical_model: Mapped[str] = mapped_column(String(128), index=True, comment="请求的逻辑模型别名")
    candidates: Mapped[list | None] = mapped_column(JSON, comment="候选端点链（primary + fallbacks）")
    rejected: Mapped[list | None] = mapped_column(JSON, comment="拒绝明细（[{endpoint, step, reason}]）")
    scores: Mapped[dict | None] = mapped_column(JSON, comment="评分明细（端点 → 四维加权分）")
    ordered: Mapped[list | None] = mapped_column(JSON, comment="评分降序后的有效端点链")
    policy_version: Mapped[str | None] = mapped_column(String(32), comment="策略版本（配置+规则集哈希，sha256 前缀）")
    decided_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), comment="决策时间")


class ApiKey(Base):
    """API 密钥表：网关侧调用方凭证（仅存哈希）。"""

    __tablename__ = "api_keys"
    __table_args__ = {"comment": "调用方 API Key：仅存 sha256 哈希，明文仅发放时返回一次"}

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    key_hash: Mapped[str] = mapped_column(String(128), unique=True, comment="Key 的 sha256 哈希（明文只在创建时返回一次）")
    name: Mapped[str | None] = mapped_column(String(128), comment="Key 名称（标识调用方）")
    rate_limit: Mapped[int] = mapped_column(Integer, default=60, comment="该 Key 的租户 RPM 上限")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, comment="是否启用（False 即鉴权拒绝）")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), comment="创建时间")


class IdempotencyKey(Base):
    """幂等键记录：TTL 24h，过期读取时惰性清理。"""

    __tablename__ = "idempotency_keys"
    __table_args__ = {"comment": "幂等键：非流式请求去重与 single-flight（TTL 24h，过期惰性清理）"}

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True, comment="自增主键")
    key: Mapped[str] = mapped_column(String(128), unique=True, index=True, comment="幂等键（Idempotency-Key 头）")
    fingerprint: Mapped[str] = mapped_column(String(64), comment="请求指纹（规范化请求体 sha256，异指纹 409）")
    status: Mapped[str] = mapped_column(String(16), comment="状态三态：in_flight/completed/failed")
    response: Mapped[dict | None] = mapped_column(JSON, comment="已完成的响应体（同键重放内容）")
    provider_request_id: Mapped[str | None] = mapped_column(String(128), comment="供应商请求 ID（对账用）")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), comment="过期时间（TTL 24h，读取时惰性清理）")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")
