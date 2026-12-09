"""模型路由：四步流水线决策，全程可解释，决策持久化 route_decisions。

路由不是"挑最强模型"，而是选"满足约束下最符合策略目标的"。
Router 只判断"能不能用"，不判断"够不够好"（后者由 Eval 离线判定写入配置）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol

from ..api.normalizers import chat_completions as chat_norm
from ..api.normalizers import responses as responses_norm
from ..core.config import AliasCfg
from ..domain.errors import CapabilityExhaustedError, DomainError, ErrorCode, Layer
from ..domain.messages import ChatRequest, ResponsesRequest
from ..providers.registry import EndpointRegistry
from .health import HealthTracker

DomainRequest = ChatRequest | ResponsesRequest


@dataclass
class Rejection:
    """单端点拒绝记录：决策可解释性的基本单元。"""

    endpoint: str
    step: str    # 被拒绝的步骤：capability / policy
    reason: str  # 人类可读拒绝原因


@dataclass
class RouteDecision:
    """路由决策记录：持久化 route_decisions 表，是 Eval 的数据契约。"""

    request_id: str
    logical_model: str
    candidates: list[str]                    # ① 候选解析结果
    rejected: list[Rejection] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    ordered: list[str] = field(default_factory=list)  # 评分降序的有效链，即 fallback 顺序
    policy_version: str = ""
    decided_at: float = field(default_factory=time.time)


class DecisionRecorder(Protocol):
    """决策持久化接口：storage 模块落地后由 repository 实现。"""

    async def record(self, decision: RouteDecision) -> None:
        """持久化一条路由决策。"""
        ...


class Router:
    """路由器：别名解析 → 能力过滤 → 策略过滤 → 评分排序。"""

    def __init__(
        self,
        registry: EndpointRegistry,
        health: HealthTracker,
        aliases: dict[str, AliasCfg],
        policy_version: str,
        recorder: DecisionRecorder | None = None,
    ) -> None:
        self._registry = registry
        self._health = health
        self._aliases = aliases
        self._policy_version = policy_version
        self._recorder = recorder

    def resolve(self, req: DomainRequest) -> tuple[RouteDecision, AliasCfg]:
        """四步流水线：① 候选解析 ② 能力过滤 ③ 策略过滤 ④ 评分排序。"""
        alias = self._aliases.get(req.requested_model)
        if alias is None:
            raise DomainError(
                ErrorCode.UNKNOWN_MODEL_ALIAS,
                f"Unknown model alias '{req.requested_model}'. See GET /v1/models.",
                layer=Layer.REQUEST,
            )

        # ① 候选解析：主端点 + fallback 链
        candidates = [alias.primary, *alias.fallbacks]
        decision = RouteDecision(
            request_id=req.request_id,
            logical_model=req.requested_model,
            candidates=candidates,
            policy_version=self._policy_version,
        )

        eligible_ids: list[str] = []
        for endpoint_id in candidates:
            entry = self._registry._entries.get(endpoint_id)
            if entry is None:
                # 配置校验保证引用存在；防御性跳过（注册表与配置不一致时）
                decision.rejected.append(Rejection(endpoint_id, "policy", "endpoint_not_registered"))
                continue
            # ② 能力过滤：复用规范化层的缺口收集逻辑
            if isinstance(req, ChatRequest):
                gaps = chat_norm.capability_gaps(req, entry.capabilities)
            else:
                gaps = responses_norm.capability_gaps(req, entry.capabilities)
            if gaps:
                decision.rejected.append(
                    Rejection(endpoint_id, "capability", f"missing: {', '.join(gaps)}")
                )
                continue
            # ③ 策略过滤：熔断状态剔除
            if not self._health.of(endpoint_id).allow_request():
                decision.rejected.append(Rejection(endpoint_id, "policy", "circuit_open"))
                continue
            eligible_ids.append(endpoint_id)

        if not eligible_ids:
            # 全部因能力缺口被拒 → 请求级 400（字段合法但 Provider 链无能力满足）；
            # 否则（含策略过滤）→ 链路耗尽 502
            if decision.rejected and all(r.step == "capability" for r in decision.rejected):
                raise CapabilityExhaustedError(
                    ErrorCode.UNSUPPORTED_CAPABILITY,
                    f"No endpoint for alias '{req.requested_model}' can satisfy the request capabilities.",
                    layer=Layer.REQUEST,
                    detail={"rejected": [r.__dict__.copy() for r in decision.rejected]},
                    route_decision=decision,  # 决策随异常上交引擎落库（可解释性不丢）
                )
            raise DomainError(
                ErrorCode.ALL_PROVIDERS_EXHAUSTED,
                f"No eligible endpoint for alias '{req.requested_model}'.",
                layer=Layer.REQUEST,
                detail={"rejected": [r.__dict__.copy() for r in decision.rejected]},
            )

        # ④ 评分：四维加权，归一化到 0~1
        weights = alias.routing
        entries = [self._registry.get(eid) for eid in eligible_ids]
        max_priority = max(e.priority for e in entries) or 1
        min_cost = min(e.blended_cost for e in entries) or 1e-9
        ttfts = [t for t in (self._health.of(e.id).p50_ttft_ms for e in entries) if t is not None]
        min_ttft = min(ttfts) if ttfts else 1.0

        for entry in entries:
            ttft = self._health.of(entry.id).p50_ttft_ms
            score = (
                weights.priority * (entry.priority / max_priority)
                + weights.cost * (min_cost / max(entry.blended_cost, 1e-9))
                + weights.health * self._health.of(entry.id).score
                + weights.latency * (min_ttft / ttft if ttft else 1.0)
            )
            decision.scores[entry.id] = score

        # sorted 稳定：同分保持配置顺序
        ordered_entries = sorted(entries, key=lambda e: decision.scores[e.id], reverse=True)
        decision.ordered = [e.id for e in ordered_entries]
        return decision, alias

    async def record(self, decision: RouteDecision) -> None:
        """持久化决策；记录器缺失时跳过，不阻塞请求链路。"""
        if self._recorder is not None:
            await self._recorder.record(decision)
