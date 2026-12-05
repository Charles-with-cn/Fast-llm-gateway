"""内存版 Trace 仓库：收集 Trace/尝试/决策记录供断言。"""
from __future__ import annotations

from fast_llm_gateway.audit.logger import AttemptRecord, TraceRecord
from fast_llm_gateway.gateway.router import RouteDecision


class InMemoryTraceRepo:
    """内存持久化替身：records/attempts/decisions 三个收集列表。"""

    def __init__(self) -> None:
        """初始化三个空的收集列表。"""
        self.records: list[TraceRecord] = []
        self.attempts: list[AttemptRecord] = []
        self.decisions: list[RouteDecision] = []

    async def insert(self, record: TraceRecord) -> None:
        """收集一条 Trace 记录。"""
        self.records.append(record)

    async def insert_attempt(self, attempt: AttemptRecord) -> None:
        """收集一条单次尝试记录。"""
        self.attempts.append(attempt)

    async def record(self, decision: RouteDecision) -> None:
        """收集一条路由决策记录。"""
        self.decisions.append(decision)
