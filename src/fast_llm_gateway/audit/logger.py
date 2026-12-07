"""审计日志：九维度 Trace 记录、敏感数据处理与异常隔离写入。"""
from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass, field
from typing import Protocol

from ..core.config import AuditCfg
from .cost import CostBreakdown

logger = logging.getLogger(__name__)


@dataclass
class TraceRecord:
    """一次调用的完整 Trace 记录：九维度，写入时冻结。"""

    # ---- 关联标识 ----
    call_id: str                                        # 网关生成的调用 ID
    run_id: str | None = None                           # Harness 透传的运行 ID，只记录不解释
    step_id: str | None = None                          # Harness 透传的步骤 ID
    # ---- 模型路由 ----
    requested_model: str = ""                           # 客户端请求的逻辑别名
    provider: str = ""                                  # 实际命中的 Provider
    resolved_model: str = ""                            # {provider}/{upstream_model}
    # ---- Prompt 契约 ----
    prompt_name: str | None = None                      # 模板名（Prompt 模式）
    prompt_version: str | None = None                   # 模板版本
    prompt_hash: str | None = None                      # Bundle 内容哈希
    # ---- 用量 ----
    usage: dict | None = None                           # Usage.model_dump()，含缓存/推理细目
    # ---- 延迟 ----
    latency_breakdown: dict = field(default_factory=dict)  # 六层延迟分解
    # ---- 可靠性 ----
    retry_count: int = 0                                # 重试次数
    fallback_chain: list[str] = field(default_factory=list)  # fallback 轨迹
    # ---- 结果与终态 ----
    finish_reason: str | None = None                    # 归一化结束原因
    terminal_state: str = "completed"                   # completed / failed / cancelled
    output_validation: str = "skipped"                  # passed / failed / skipped
    # ---- 错误 ----
    error_code: str | None = None                       # 稳定错误码
    error_detail: str | None = None                     # 失败根因结构明细 JSON（仅审计，不外发客户端）
    error_http_status: int | None = None                # 对外映射的 HTTP 状态码
    provider_request_id: str | None = None              # 上游请求 ID（对账用）
    reasoning_content: str | None = None                # 思维链聚合内容（与 content 平级独立，同受敏感策略处理）
    # ---- 成本 ----
    cost: CostBreakdown | None = None                   # 成本分解（写入时冻结）
    # ---- 内容（已按敏感策略处理） ----
    content: str | None = None
    # 语义规则集引用（"name@version#hash"）：回答"当时按哪版规则判的"。未配置规则校验时为 None。
    semantic_ruleset: str | None = None
    # L4 业务规则违规摘要（JSON：[{rule_id, type, summary}]）：只记违规明细，不含完整 Prompt/响应原文。无违规为 None。
    semantic_violations: str | None = None


@dataclass
class AttemptRecord:
    """单次尝试记录：重试/fallback/修复的每一跳一条，与真实调用次数一致。"""

    call_id: str                              # 所属调用 ID
    attempt_no: int                           # 尝试序号（fallback 链全局累计）
    provider: str                             # 本跳 Provider
    model: str                                # 本跳上游模型
    layer_failed: str | None = None           # 失败层级（None 表示成功）
    error_code: str | None = None             # 失败错误码
    error_message: str | None = None          # 失败根因短文本（入库前截断 500 字符；成功为 None）
    error_detail: str | None = None           # 失败根因结构明细 JSON（入库前截断 1000 字符；成功为 None）
    latency_ms: int = 0                       # 本跳耗时
    parent_attempt_id: int | None = None      # 修复调用关联原调用


class TraceRepo(Protocol):
    """Trace 持久化协议：storage 模块的 repository 实现。"""

    async def insert(self, record: TraceRecord) -> None:
        """写入一条 Trace 记录。"""
        ...

    async def insert_attempt(self, attempt: AttemptRecord) -> None:
        """写入一条单次尝试记录。"""
        ...


class AuditLogger:
    """审计日志器：敏感数据处理 + Trace 写入（内置异常隔离）。"""

    def __init__(self, cfg: AuditCfg, repo: TraceRepo | None = None) -> None:
        """初始化：预编译脱敏正则；repo 缺省时仅做处理不持久化。"""
        self._cfg = cfg
        self._repo = repo
        self._patterns = [re.compile(p) for p in cfg.mask_patterns]

    def sanitize(self, text: str | None) -> str | None:
        """按档位处理：none 丢弃 / sample 采样 / masked 正则脱敏 / full 原样。"""
        if text is None:
            return None
        mode = self._cfg.store_content
        if mode == "none":
            return None
        if mode == "sample":
            return text if random.random() < self._cfg.sample_rate else None
        if mode == "masked":
            for pattern in self._patterns:
                text = pattern.sub("***", text)
            return text
        return text  # full：原样保留

    async def record(self, record: TraceRecord) -> None:
        """写入 Trace：内置异常隔离，可观测性失败不得把成功调用变成 500。"""
        if self._repo is None:
            return  # 未接入持久化：静默跳过
        try:
            await self._repo.insert(record)
        except Exception:
            logger.warning("trace write failed", exc_info=True)

    async def record_attempt(self, attempt: AttemptRecord) -> None:
        """写入单次尝试记录：与 record 同样的异常隔离；error_message 截断 500 字符防爆列宽。"""
        if self._repo is None:
            return  # 未接入持久化：静默跳过
        if attempt.error_message is not None:
            attempt.error_message = attempt.error_message[:500]
        if attempt.error_detail is not None:
            attempt.error_detail = attempt.error_detail[:1000]
        try:
            await self._repo.insert_attempt(attempt)
        except Exception:
            logger.warning("attempt write failed", exc_info=True)
