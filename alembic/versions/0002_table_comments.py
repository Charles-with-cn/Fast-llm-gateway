"""表与列中文注释：五表应用数据库级 COMMENT（表注释 + 逐列注释）。

表级用 PG 原生 COMMENT ON TABLE；列级用 op.alter_column(comment=...)（PG 翻译为
COMMENT ON COLUMN）。downgrade 对称移除（comment=None / IS NULL）。

Revision ID: 0002_table_comments
Revises: 0001_initial
Create Date: 2026-12-05
"""
from __future__ import annotations

from alembic import op

revision = "0002_table_comments"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

# 表级注释
_TABLE_COMMENTS = {
    "call_records": "调用审计主记录：每次调用的九维度 Trace（关联/路由/Prompt/用量/延迟/弹性/终态/错误/成本）",
    "call_attempts": "单次尝试记录：重试/fallback/修复的每一跳一条，与真实调用次数一致",
    "route_decisions": "路由决策记录：Eval 数据契约，每次决策的候选/拒绝/评分/胜者留痕",
    "api_keys": "调用方 API Key：仅存 sha256 哈希，明文仅发放时返回一次",
    "idempotency_keys": "幂等键：非流式请求去重与 single-flight（TTL 24h，过期惰性清理）",
}

# 列级注释：{表: {列: 注释}}（与 storage/models.py 的 comment= 一一对应）
_COLUMN_COMMENTS: dict[str, dict[str, str]] = {
    "call_records": {
        "id": "自增主键",
        "call_id": "调用唯一标识（网关生成）",
        "run_id": "Harness 透传的 Run 关联标识，只记录不解释",
        "step_id": "Harness 透传的 Step 关联标识，只记录不解释",
        "requested_model": "请求的逻辑模型别名",
        "provider": "实际命中的 Provider 名称",
        "resolved_model": "实际命中的端点（{provider}/{upstream_model}）",
        "prompt_name": "Prompt 模板名称（Prompt 模式调用时记录）",
        "prompt_version": "Prompt 模板版本",
        "prompt_hash": "Prompt Bundle 内容哈希（sha256 前 16 位）",
        "usage": "用量细目 JSON（prompt/completion/total/cached/reasoning tokens）",
        "latency_breakdown": "延迟分层 JSON（route/queue/headers/TTFT/total 等）",
        "retry_count": "本端点内重试次数",
        "fallback_chain": "fallback 轨迹（按尝试顺序的端点链）",
        "finish_reason": "上游完成原因（stop/length/tool_calls 等）",
        "terminal_state": "流终态三态：completed/failed/cancelled",
        "output_validation": "输出校验结果：passed/failed/skipped",
        "error_code": "失败错误码（统一错误词汇，成功为 NULL）",
        "error_http_status": "错误对外映射的 HTTP 状态码",
        "provider_request_id": "上游请求 ID（与供应商对账用）",
        "cost": "冻结成本 JSON（分项金额 + price_version 价格版本）",
        "content": "输出内容（已按敏感数据策略采样/脱敏）",
        "semantic_ruleset": "语义规则集引用（name@version#hash）：当时按哪版规则判的；未配置规则校验为 NULL",
        "semantic_violations": "L4 业务规则违规摘要 JSON（[{rule_id, type, summary}]）：只记明细不含原文；无违规为 NULL",
        "created_at": "记录创建时间",
    },
    "call_attempts": {
        "id": "自增主键",
        "call_id": "所属调用标识（关联 call_records.call_id）",
        "attempt_no": "尝试序号（fallback 链全局累计，从 1 起）",
        "provider": "本跳 Provider 名称",
        "model": "本跳上游模型",
        "layer_failed": "失败层级（transport/provider/protocol/semantic；成功为 NULL）",
        "error_code": "本跳错误码（成功为 NULL）",
        "latency_ms": "本跳耗时（毫秒）",
        "parent_attempt_id": "修复调用关联的原尝试 ID",
        "created_at": "记录创建时间",
    },
    "route_decisions": {
        "id": "自增主键",
        "request_id": "请求标识（关联调用）",
        "logical_model": "请求的逻辑模型别名",
        "candidates": "候选端点链（primary + fallbacks）",
        "rejected": "拒绝明细（[{endpoint, step, reason}]）",
        "scores": "评分明细（端点 → 四维加权分）",
        "ordered": "评分降序后的有效端点链",
        "policy_version": "策略版本（配置+规则集哈希，sha256 前缀）",
        "decided_at": "决策时间",
    },
    "api_keys": {
        "id": "自增主键",
        "key_hash": "Key 的 sha256 哈希（明文只在创建时返回一次）",
        "name": "Key 名称（标识调用方）",
        "rate_limit": "该 Key 的租户 RPM 上限",
        "is_active": "是否启用（False 即鉴权拒绝）",
        "created_at": "创建时间",
    },
    "idempotency_keys": {
        "id": "自增主键",
        "key": "幂等键（Idempotency-Key 头）",
        "fingerprint": "请求指纹（规范化请求体 sha256，异指纹 409）",
        "status": "状态三态：in_flight/completed/failed",
        "response": "已完成的响应体（同键重放内容）",
        "provider_request_id": "供应商请求 ID（对账用）",
        "expires_at": "过期时间（TTL 24h，读取时惰性清理）",
        "created_at": "创建时间",
    },
}


def upgrade() -> None:
    """应用五表表级与列级中文注释。"""
    for table, comment in _TABLE_COMMENTS.items():
        op.execute(f"COMMENT ON TABLE {table} IS '{comment}'")
    for table, columns in _COLUMN_COMMENTS.items():
        for column, comment in columns.items():
            op.alter_column(table, column, comment=comment)


def downgrade() -> None:
    """移除五表表级与列级注释（对称回滚）。"""
    for table in _TABLE_COMMENTS:
        op.execute(f"COMMENT ON TABLE {table} IS NULL")
    for table, columns in _COLUMN_COMMENTS.items():
        for column in columns:
            op.alter_column(table, column, comment=None)
