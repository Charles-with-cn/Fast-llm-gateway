"""审计持久化：TraceRecord / RouteDecision 的 PostgreSQL 写入实现。"""
from __future__ import annotations

from ...audit.logger import AttemptRecord, TraceRecord
from ...gateway.router import RouteDecision
from ..models import CallAttempt, CallRecord, RouteDecisionRecord


class PgAuditRepo:
    """PostgreSQL 审计仓库：同时实现 TraceRepo 与 DecisionRecorder 两协议。"""

    def __init__(self, session_factory) -> None:  # type: ignore[no-untyped-def]
        """以异步会话工厂初始化。"""
        self._session_factory = session_factory

    async def insert(self, record: TraceRecord) -> None:
        """写入一条调用 Trace（call_records 表）。"""
        async with self._session_factory() as session:
            session.add(CallRecord(
                call_id=record.call_id,
                run_id=record.run_id,
                step_id=record.step_id,
                requested_model=record.requested_model,
                provider=record.provider,
                resolved_model=record.resolved_model,
                prompt_name=record.prompt_name,
                prompt_version=record.prompt_version,
                prompt_hash=record.prompt_hash,
                usage=record.usage,
                latency_breakdown=record.latency_breakdown,
                retry_count=record.retry_count,
                fallback_chain=record.fallback_chain,
                finish_reason=record.finish_reason,
                terminal_state=record.terminal_state,
                output_validation=record.output_validation,
                error_code=record.error_code,
                error_detail=record.error_detail,
                error_http_status=record.error_http_status,
                provider_request_id=record.provider_request_id,
                cost=record.cost.__dict__ if record.cost else None,
                content=record.content,
                reasoning_content=record.reasoning_content,
                semantic_ruleset=record.semantic_ruleset,
                semantic_violations=record.semantic_violations,
            ))
            await session.commit()

    async def insert_attempt(self, attempt: AttemptRecord) -> None:
        """写入一条单次尝试记录（call_attempts 表）。"""
        async with self._session_factory() as session:
            session.add(CallAttempt(
                call_id=attempt.call_id,
                attempt_no=attempt.attempt_no,
                provider=attempt.provider,
                model=attempt.model,
                layer_failed=attempt.layer_failed,
                error_code=attempt.error_code,
                error_message=attempt.error_message,
                error_detail=attempt.error_detail,
                latency_ms=attempt.latency_ms,
                parent_attempt_id=attempt.parent_attempt_id,
            ))
            await session.commit()

    async def record(self, decision: RouteDecision) -> None:
        """写入一条路由决策（route_decisions 表）。"""
        async with self._session_factory() as session:
            session.add(RouteDecisionRecord(
                request_id=decision.request_id,
                logical_model=decision.logical_model,
                candidates=decision.candidates,
                rejected=[r.__dict__ for r in decision.rejected],
                scores=decision.scores,
                ordered=decision.ordered,
                policy_version=decision.policy_version,
            ))
            await session.commit()
