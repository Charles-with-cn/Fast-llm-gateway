"""Gateway 门面：编排 Router + 重试 + fallback + 健康反馈 + 结构化修复 + 许可控制 + Trace/指标采集。"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import date
from typing import AsyncIterator, Protocol

from ..audit.cost import compute_cost
from ..audit.logger import AttemptRecord, AuditLogger, TraceRecord
from ..audit.metrics import observe_call
from ..audit.timing import CallTimer
from ..core.config import GatewayConfig, RepairCfg
from ..domain.capabilities import ApiShape
from ..domain.errors import (
    ERROR_HTTP_MAP,
    CapabilityExhaustedError,
    DomainError,
    ErrorCode,
    Layer,
    Stage,
)
from ..domain.events import (
    ContentDelta,
    ReasoningDelta,
    Done,
    ErrorEvent,
    MessageStart,
    Notice,
    StreamEvent,
    TerminalState,
    ToolCallDelta,
    UsageEvent,
)
from ..domain.messages import (
    AssistantResult,
    ChatRequest,
    Message,
    ResponseFormat,
    ResponsesRequest,
    Role,
    Usage,
)
from ..middleware.rate_limit import AdmissionControl
from ..providers.base import collect
from ..validation.semantic import SemanticValidator
from ..providers.registry import EndpointEntry, EndpointRegistry
from .fallback import FallbackChain
from .health import HealthTracker
from .retry import RequestBudget, RetryExecutor
from .router import DomainRequest, Router
from .streaming import StreamTerminal, gate_stream
from .token_estimator import estimate_messages_tokens
from .translate import chat_to_responses, responses_to_chat

logger = logging.getLogger(__name__)

# 修复提示词固定模板：只注入 Schema 与校验错误摘要，不泄露路由策略与内部信息
REPAIR_TEMPLATE = (
    "The previous response failed JSON schema validation.\n"
    "Schema: {schema}\n"
    "Error: {error}\n"
    "Return only a corrected JSON object."
)


@dataclass
class ValidationResult:
    """结构化校验结果：error 非 None 为违规摘要；extracted 为剥围栏后的规范 JSON 文本。"""

    error: str | None = None
    extracted: str | None = None


class StructuredValidator(Protocol):
    """结构化输出本地校验协议（validation/semantic 模块落地后替换为完整实现）。"""

    def validate(self, content: str, response_format: ResponseFormat | None) -> ValidationResult:
        """本地校验结构化输出：error 非 None 为违规摘要（注入修复模板），extracted 为规范 JSON 文本。"""
        ...


class JsonSchemaValidator:
    """jsonschema 库本地校验：第二层保证，供应商的 Schema 保证不等于应用层安全。"""

    def validate(self, content: str, response_format: ResponseFormat | None) -> ValidationResult:
        """按声明的 JSON Schema 校验输出：先剥围栏再解析，json_object 做 parse-only，json_schema 全量校验。"""
        if response_format is None or response_format.type not in ("json_schema", "json_object"):
            return ValidationResult()
        extracted = _extract_json(content)
        try:
            data = json.loads(extracted)
        except json.JSONDecodeError as exc:
            return ValidationResult(error=f"invalid JSON: {exc}")
        if response_format.type == "json_object" or not response_format.json_schema:
            return ValidationResult(extracted=extracted)      # parse-only 通过
        import jsonschema  # 延迟 import：未启用结构化输出的部署不强制该依赖

        # json_schema 结构为 {name, schema, strict}，取内层 schema 作为校验依据
        schema = response_format.json_schema.get("schema", response_format.json_schema)
        try:
            jsonschema.validate(data, schema)
        except jsonschema.ValidationError as exc:
            return ValidationResult(error=exc.message)
        return ValidationResult(extracted=extracted)


def _extract_json(content: str) -> str:
    """最小 JSON 提取：剥离 Markdown code fence 后再解析。

    只做确定性剥离（```json ... ``` 围栏），不做任意修复；
    提取失败原样返回，交给 json.loads 判定并进入修复链路。
    """
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = lines[1:]  # 去掉开头围栏行（```json / ```）
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]  # 去掉结尾围栏行
        return "\n".join(lines).strip()
    return content


def _structured_format(req: DomainRequest) -> ResponseFormat | None:
    """取请求的结构化格式（双形态统一访问口）。"""
    return req.response_format if isinstance(req, ChatRequest) else req.text_format


class GatewayEngine:
    """Gateway 门面实现：路由决策驱动的 fallback 链 × 重试循环 + 结构化修复 + 可观测性。"""

    def __init__(
        self,
        cfg: GatewayConfig,
        registry: EndpointRegistry,
        router: Router,
        health: HealthTracker,
        audit: AuditLogger,
        admission: AdmissionControl,
        validator: StructuredValidator | None = None,
        semantic: SemanticValidator | None = None,
    ) -> None:
        self._cfg = cfg
        self._registry = registry
        self._router = router
        self._health = health
        self._audit = audit
        self._admission = admission
        self._validator = validator or JsonSchemaValidator()
        self._semantic = semantic  # L4 业务规则校验器（None 表示未启用）

    @property
    def health_tracker(self) -> HealthTracker:
        """健康追踪器访问口：探测器装配与 /health/providers 快照使用。"""
        return self._health

    def health_snapshot(self) -> list[dict]:
        """全端点健康快照（/health/providers 出口）。"""
        return self._health.snapshot()

    async def chat(
        self,
        req: ChatRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AssistantResult:
        """Chat 形态非流式调用：非流式 = 事件流的聚合形态；结构化校验在 _run 内完成（write-once）。"""
        try:
            return await collect(self.chat_stream(req, run_id, step_id, prompt_info, tenant_key, tenant_rpm))
        except DomainError as err:
            # _run 内校验失败：trace 已落 FAILED（write-once），此处接管修复循环
            if err.code is ErrorCode.SCHEMA_VIOLATION and req.response_format:
                bad = AssistantResult(
                    message=Message(role=Role.ASSISTANT, content=err.detail.get("bad_output", "")),
                    finish_reason="stop",
                    resolved_model="",
                )
                return await self._repair_loop(req, bad)
            raise

    def chat_stream(
        self,
        req: ChatRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Chat 形态流式调用。"""
        return self._run(req, "chat", run_id, step_id, prompt_info, tenant_key, tenant_rpm)

    def responses_stream(
        self,
        req: ResponsesRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Responses 形态流式调用。"""
        return self._run(req, "responses", run_id, step_id, prompt_info, tenant_key, tenant_rpm)

    async def responses(
        self,
        req: ResponsesRequest,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AssistantResult:
        """Responses 形态非流式调用：事件流聚合形态；结构化校验在 _run 内完成（write-once）。"""
        try:
            return await collect(self.responses_stream(req, run_id, step_id, prompt_info, tenant_key, tenant_rpm))
        except DomainError as err:
            # _run 内校验失败：trace 已落 FAILED，此处接管修复循环（与 chat 同口径）
            if err.code is ErrorCode.SCHEMA_VIOLATION and req.text_format:
                bad = AssistantResult(
                    message=Message(role=Role.ASSISTANT, content=err.detail.get("bad_output", "")),
                    finish_reason="stop",
                    resolved_model="",
                )
                return await self._repair_loop(req, bad)
            raise

    async def _safe_audit(self, coro) -> None:  # type: ignore[no-untyped-def]
        """Trace 异常隔离：审计写入失败降级为 warning，绝不传播到请求链路，防止成功调用因可观测性故障变 500。"""
        try:
            await coro
        except Exception:
            logger.warning("audit write failed", exc_info=True)

    async def _repair_loop(self, req: DomainRequest, result: AssistantResult) -> AssistantResult:
        """非流式修复：有限次数、共享请求预算；修复输出在 _run 内完成校验（write-once），通过即交付，耗尽明确报错。"""
        repair_cfg = self._cfg.aliases[req.requested_model].repair
        if not repair_cfg.enabled:
            raise self._schema_error(req)
        for attempt in range(1, repair_cfg.max_attempts + 1):
            repair_req = self._build_repair_request(req, result, attempt)
            try:
                return await collect(self._run(repair_req, "chat", None, None, None))  # 修复输出已在 _run 内校验通过，直接交付
            except DomainError as repair_err:
                if repair_err.code is not ErrorCode.SCHEMA_VIOLATION:
                    raise  # 非校验失败（传输/供应商等）：不嵌套重试，原样上抛
                result = AssistantResult(
                    message=Message(role=Role.ASSISTANT, content=repair_err.detail.get("bad_output", "")),
                    finish_reason="stop",
                    resolved_model="",
                )  # 校验仍失败：以最新输出进入下一轮修复
        raise self._schema_error(req)

    def _build_repair_request(self, req: DomainRequest, bad: AssistantResult, attempt: int) -> ChatRequest:
        """构造修复请求：统一 chat 形态（responses 原请求经翻译器还原），新 call_id 关联原调用。"""
        base = req if isinstance(req, ChatRequest) else responses_to_chat(req)
        fmt = base.response_format
        bad_content = bad.message.content if isinstance(bad.message.content, str) else ""
        error = self._validator.validate(bad_content, fmt).error or "unknown validation error"
        return base.model_copy(update={
            "request_id": f"{req.request_id}-repair-{attempt}",
            "messages": [
                *base.messages,
                bad.message,
                Message(role=Role.USER, content=REPAIR_TEMPLATE.format(
                    schema=json.dumps(fmt.json_schema, ensure_ascii=False) if fmt and fmt.json_schema else "{}",
                    error=error,
                )),
            ],
        })

    def _schema_error(self, req: ChatRequest) -> DomainError:
        """生成修复耗尽/未启用时的明确错误（schema_violation）。"""
        return DomainError(
            ErrorCode.SCHEMA_VIOLATION,
            f"Output for alias '{req.requested_model}' violated the declared JSON schema and repair was not possible.",
            layer=Layer.SEMANTIC,
        )

    async def _repair_text(self, req: DomainRequest, bad_text: str, repair_cfg: RepairCfg) -> str | None:
        """流式路径的结构化修复：以聚合文本构造修复请求，非流式重试并重新校验，全部失败返回 None。"""
        fmt = _structured_format(req)
        for attempt in range(1, repair_cfg.max_attempts + 1):
            bad_result = AssistantResult(
                message=Message(role=Role.ASSISTANT, content=bad_text),
                finish_reason="stop",
                resolved_model="",
            )
            repair_req = self._build_repair_request(req, bad_result, attempt)
            try:
                result = await collect(self._run(repair_req, "chat", None, None, None))
            except DomainError:
                return None  # 修复调用本身失败：不再嵌套重试，直接判修复失败
            content = result.message.content
            if isinstance(content, str):
                if self._validator.validate(content, fmt).error is None:
                    return content
                bad_text = content  # 仍未通过：以最新输出继续下一轮修复
        return None

    async def _record_trace(
        self,
        *,
        req: DomainRequest,
        entry: EndpointEntry,
        timer: CallTimer,
        terminal: StreamTerminal,
        usage: Usage | None,
        finish_reason: str | None,
        validation_state: str,
        err_code: str | None,
        err_detail: str | None,
        provider_request_id: str | None,
        retry_count: int,
        chain: FallbackChain,
        content: str | None,
        reasoning_content: str | None,
        run_id: str | None,
        step_id: str | None,
        prompt_info: dict | None,
        semantic_ruleset: str | None = None,
        semantic_violations: str | None = None,
    ) -> None:
        """组装并写入一次端点调用的 Trace 与指标（写入失败不传播，防止成功调用变 500）。"""
        timer.mark("done")  # 兜底打点：失败路径无自然 done——done 语义 = 调用终结时刻（正常或失败），mark 保留首次不影响成功流
        breakdown = timer.breakdown()
        cost = compute_cost(usage, entry.prices, date.today())
        status = "success" if terminal.state is TerminalState.COMPLETED else "error"
        trace = TraceRecord(
            call_id=req.request_id,
            run_id=run_id,
            step_id=step_id,
            requested_model=req.requested_model,
            provider=entry.provider.name,
            resolved_model=entry.id,
            prompt_name=(prompt_info or {}).get("name"),
            prompt_version=(prompt_info or {}).get("version"),
            prompt_hash=(prompt_info or {}).get("hash"),
            usage=usage.model_dump() if usage else None,
            latency_breakdown=breakdown,
            retry_count=retry_count,
            fallback_chain=list(chain.walked),
            finish_reason=finish_reason,
            terminal_state=terminal.state.value if terminal.state else "failed",
            output_validation=validation_state,
            error_code=err_code,
            error_detail=err_detail,
            error_http_status=ERROR_HTTP_MAP[ErrorCode(err_code)][0] if err_code else None,
            provider_request_id=provider_request_id,
            cost=cost,
            content=self._audit.sanitize(content),
            reasoning_content=self._audit.sanitize(reasoning_content),  # 思维链同受敏感策略处理（none 档落 NULL）
            semantic_ruleset=semantic_ruleset,
            semantic_violations=semantic_violations,
        )
        await self._audit.record(trace)
        try:
            observe_call(
                alias=req.requested_model,
                provider=entry.provider.name,
                status=status,
                error_code=err_code or "",
                ttft_ms=breakdown["time_to_first_token_ms"] or None,
                total_ms=breakdown["total_ms"] or None,
                cost=cost.total_cost if cost else None,
            )
        except Exception:
            logger.warning("metrics observe failed", exc_info=True)

    async def _record_rejection(
        self,
        *,
        req: DomainRequest,
        timer: CallTimer,
        err: DomainError,
        run_id: str | None,
        step_id: str | None,
        prompt_info: dict | None,
    ) -> None:
        """许可拒绝留痕：无端点 REJECTED Trace（provider/resolved_model 空串 = 未命中任何端点）。

        terminal_state="rejected"：区别于 failed（端点执行失败）——拒绝发生在任何上游调用之前。
        不发 metrics：无 provider 维度，请求级拒绝的指标口径后续单独设计。
        """
        timer.mark("done")  # 拒绝即终结：兜底打点保证 total_ms 真实（同 ③ 口径）
        trace = TraceRecord(
            call_id=req.request_id,
            run_id=run_id,
            step_id=step_id,
            requested_model=req.requested_model,
            # provider / resolved_model 留默认空串：未命中任何端点
            prompt_name=(prompt_info or {}).get("name"),
            prompt_version=(prompt_info or {}).get("version"),
            prompt_hash=(prompt_info or {}).get("hash"),
            latency_breakdown=timer.breakdown(),
            terminal_state="rejected",
            error_code=err.code.value,
            error_detail=json.dumps(err.detail, ensure_ascii=False, default=str) if err.detail else None,
            error_http_status=ERROR_HTTP_MAP[err.code][0],
        )
        await self._audit.record(trace)

    async def _run(
        self,
        req: DomainRequest,
        shape: str,
        run_id: str | None = None,
        step_id: str | None = None,
        prompt_info: dict | None = None,
        tenant_key: str = "default",
        tenant_rpm: int | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """核心编排：fallback 链 × 重试循环，首个内容事件成功输出前的失败均可 fallback；全程 Trace/指标采集。"""
        timer = CallTimer()
        timer.mark("route_start")
        try:
            decision, alias = self._router.resolve(req)
        except DomainError as err:
            # 路由层拒绝留痕：能力全拒先落 RouteDecision（可解释性不丢），再落无端点 REJECTED trace；
            # resolve 失败时到不了 acquire，与 429 许可拒绝天然不相交（同一请求至多一条 REJECTED）
            if isinstance(err, CapabilityExhaustedError) and err.route_decision is not None:
                await self._router.record(err.route_decision)
            await self._record_rejection(
                req=req, timer=timer, err=err, run_id=run_id, step_id=step_id, prompt_info=prompt_info
            )
            raise
        timer.mark("route_end")
        await self._router.record(decision)

        # 租户标识来自鉴权层（request.state.tenant_key / tenant_rpm），未鉴权时为 default
        # TPM 守门估算：输入估算 + 输出预留；Responses 的 str input 包装复用估算器
        if isinstance(req, ChatRequest):
            est_messages = req.messages
        elif isinstance(req.input, str):
            est_messages = [Message(role=Role.USER, content=req.input)]
        else:
            est_messages = req.input
        estimated = estimate_messages_tokens(est_messages) + (req.max_output_tokens or 0)
        try:
            slot = self._admission.acquire(
                tenant_key=tenant_key,
                alias=req.requested_model,
                provider=None,
                estimated_tokens=estimated,
                tenant_rpm=tenant_rpm,
                call_id=req.request_id,
            )
        except DomainError as err:
            # 许可拒绝留痕：无端点 REJECTED Trace 后原样上抛（acquire 成功后才进入下方 try/finally）
            await self._record_rejection(
                req=req, timer=timer, err=err, run_id=run_id, step_id=step_id, prompt_info=prompt_info
            )
            raise
        try:
            budget = RequestBudget(alias.budget)
            chain = FallbackChain(decision)
            last_err: DomainError | None = None
            accumulated: list[str] = []  # 已流出内容累积：中途失败时落审计，保证用户所见与 Trace 一致（仅 ContentDelta；思维链 ReasoningDelta 不入审计内容）
            reasoning_parts: list[str] = []  # 思维链累积：聚合后独立落 traces.reasoning_content（与 content 平级分离）
            attempt_seq = 0              # 尝试序号：fallback 链全局累计

            while (endpoint_id := chain.next()) is not None:
                entry = self._registry.get(endpoint_id)
                retry = RetryExecutor(alias.retry, budget)
                attempt = 1
                recorded_success = False
                terminal = StreamTerminal()          # 每端点独立终态机，Trace 以最终状态为准
                provider_request_id: str | None = None
                last_usage: Usage | None = None
                finish_reason: str | None = None
                validation_state = "skipped"         # 结构化校验结果：passed / failed / skipped
                err_code: str | None = None
                err_detail: str | None = None  # 失败根因结构明细 JSON（与 err_code 同生命周期，成功为 None）
                text_parts: list[str] = []           # 本端点聚合输出文本（结构化校验用）
                semantic_ruleset: str | None = None      # L4 规则集引用（name@version#hash）
                semantic_violations: str | None = None   # L4 违规摘要 JSON
                try:
                    while True:
                        attempt_seq += 1
                        attempt_started = time.monotonic()
                        ttft_box: list[float] = []  # on_ttft 回调的传出通道
                        provider_slot = None        # 供应商槽按尝试粒度持有

                        def on_ttft(ms: float) -> None:
                            """TTFT 回调：传出毫秒值并打点 first_token。"""
                            ttft_box.append(ms)
                            timer.mark("first_token")

                        try:
                            # 供应商槽按尝试粒度获取：全局/租户槽由外层持有，此处不重复计数
                            provider_slot = self._admission.acquire_provider(entry.provider.name)
                            # 客户端形态与上游协议解耦：端点原生支持客户端形态则直连，
                            # 否则桥接翻译到端点原生形态（原生优先，桥接兜底）
                            if shape == "chat":
                                assert isinstance(req, ChatRequest)
                                if ApiShape.CHAT_COMPLETIONS in entry.capabilities.api_shapes:
                                    raw_stream = entry.adapter.chat_stream(req)
                                else:
                                    raw_stream = entry.adapter.responses_stream(chat_to_responses(req))
                            else:
                                assert isinstance(req, ResponsesRequest)
                                if ApiShape.RESPONSES in entry.capabilities.api_shapes:
                                    raw_stream = entry.adapter.responses_stream(req)
                                else:
                                    raw_stream = entry.adapter.chat_stream(responses_to_chat(req))
                            stream = gate_stream(
                                raw_stream,
                                alias.budget.ttft_timeout,
                                terminal,
                                on_ttft=on_ttft,
                            )
                            attempt_parts: list[str] = []
                            async for event in stream:
                                if isinstance(event, MessageStart):
                                    provider_request_id = event.provider_request_id
                                    timer.mark("headers")  # headers 以首个事件到达时刻近似
                                elif isinstance(event, ContentDelta):
                                    attempt_parts.append(event.text)
                                    accumulated.append(event.text)
                                elif isinstance(event, ReasoningDelta):
                                    reasoning_parts.append(event.text)  # 思维链只聚合留痕，不影响回答累积与结构化校验
                                elif isinstance(event, UsageEvent):
                                    last_usage = event.usage
                                    # TPM 对账：以真实 usage 替换准入时的估算记录
                                    self._admission.reconcile_tpm(
                                        req.requested_model, req.request_id, event.usage.total_tokens
                                    )
                                elif isinstance(event, Done):
                                    finish_reason = event.finish_reason
                                # 首个内容事件到达即记健康成功（每端点只记一次）
                                if isinstance(event, (ContentDelta, ToolCallDelta)) and not recorded_success:
                                    self._health.record_result(
                                        endpoint_id, True, ttft_box[0] if ttft_box else None
                                    )
                                    recorded_success = True
                                yield event
                            timer.mark("done")
                            text_parts = attempt_parts

                            # 流正常结束：结构化输出本地校验（write-once：流式/非流式/双形态统一在此判定，
                            # 非流式失败落 FAILED Trace 后抛出，由 chat()/responses() 接管修复循环，不再二次校验）
                            fmt = _structured_format(req)
                            if terminal.state is TerminalState.COMPLETED and fmt is not None:
                                repair_cfg = self._cfg.aliases[req.requested_model].repair
                                full_text = "".join(text_parts)
                                vr = self._validator.validate(full_text, fmt)
                                if vr.error is None:
                                    validation_state = "passed"
                                    if vr.extracted is not None and vr.extracted != full_text:
                                        # 交付规范化：剥围栏后以规范 JSON 重发（复用修复路径 Notice+重发模式）
                                        yield Notice(reason="output_normalized", attempt=0)
                                        text_parts = [vr.extracted]
                                        accumulated[:] = [vr.extracted]  # 审计与交付口径一致
                                        yield ContentDelta(text=vr.extracted)
                                elif req.stream and repair_cfg.enabled:
                                    yield Notice(reason="schema_repair", attempt=1)   # 先发通知，客户端丢弃此前累积内容
                                    repaired = await self._repair_text(req, full_text, repair_cfg)
                                    if repaired is not None:
                                        validation_state = "passed"
                                        text_parts = [repaired]
                                        yield ContentDelta(text=repaired)
                                    else:
                                        validation_state = "failed"
                                        err_code = ErrorCode.SCHEMA_VIOLATION.value
                                        yield ErrorEvent(
                                            code=ErrorCode.SCHEMA_VIOLATION.value,
                                            message=f"Output for alias '{req.requested_model}' violated the declared JSON schema and repair was exhausted.",
                                            layer=Layer.SEMANTIC.value,
                                        )
                                        terminal.transition(TerminalState.FAILED, "schema_violation")
                                elif req.stream:
                                    validation_state = "failed"
                                    err_code = ErrorCode.SCHEMA_VIOLATION.value
                                else:
                                    # 非流式：write-once 落 FAILED Trace 后抛出（SCHEMA_VIOLATION 不可重试/fallback，直达 chat()）
                                    validation_state = "failed"
                                    err_code = ErrorCode.SCHEMA_VIOLATION.value
                                    # 内容未交付客户端：终态覆写 FAILED（transition 拒迁已有终态，此处直接覆写保证 Trace 口径）
                                    terminal.state = TerminalState.FAILED
                                    terminal.reason = "schema_violation"
                                    raise DomainError(
                                        ErrorCode.SCHEMA_VIOLATION,
                                        f"Output for alias '{req.requested_model}' violated the declared JSON schema.",
                                        layer=Layer.SEMANTIC,
                                        stage=Stage.VALIDATE_OUTPUT,
                                        detail={"bad_output": full_text, "validation_error": vr.error},
                                    )
                            # L4 业务规则校验：结构化校验之后、终态迁移之前。
                            # 非流式抛出拒绝（不可重试/fallback），流式发 ErrorEvent 终止
                            # （内容已流出不撤回、不重试、不拼接）；audit_only 仅记 Trace 放行。
                            if (
                                terminal.state is TerminalState.COMPLETED
                                and shape == "chat"
                                and isinstance(req, ChatRequest)
                                and self._semantic is not None
                                and self._cfg.aliases[req.requested_model].semantic_rules
                            ):
                                violations = self._semantic.validate(
                                    "".join(text_parts),
                                    self._cfg.aliases[req.requested_model].semantic_rules,
                                )
                                if violations:
                                    semantic_ruleset = violations[0].ruleset
                                    semantic_violations = json.dumps(
                                        [
                                            {"rule_id": v.rule_id, "type": v.type, "summary": v.summary}
                                            for v in violations
                                        ],
                                        ensure_ascii=False,
                                    )
                                    if any(v.on_fail == "truncate" for v in violations):
                                        err_code = ErrorCode.BUSINESS_RULE_VIOLATION.value
                                        validation_state = "failed"
                                        if req.stream:
                                            yield ErrorEvent(
                                                code=ErrorCode.BUSINESS_RULE_VIOLATION.value,
                                                message="Output violates business rules",
                                                layer=Layer.SEMANTIC.value,
                                            )
                                            terminal.transition(
                                                TerminalState.FAILED, "business_rule_violation"
                                            )
                                        else:
                                            raise DomainError(
                                                ErrorCode.BUSINESS_RULE_VIOLATION,
                                                "Output violates business rules",
                                                layer=Layer.SEMANTIC,
                                                stage=Stage.VALIDATE_OUTPUT,
                                                detail={
                                                    "violations": [
                                                        v.summary for v in violations
                                                    ]
                                                },
                                            )
                            # 成功跳：记录尝试明细后结束
                            await self._audit.record_attempt(AttemptRecord(
                                call_id=req.request_id,
                                attempt_no=attempt_seq,
                                provider=entry.provider.name,
                                model=entry.model,
                                latency_ms=int((time.monotonic() - attempt_started) * 1000),
                            ))
                            return  # 流正常结束
                        except DomainError as err:
                            err_code = err.code.value
                            err_detail = json.dumps(err.detail, ensure_ascii=False, default=str) if err.detail else None
                            last_err = err
                            self._health.record_result(endpoint_id, False)
                            # 失败跳：记录尝试明细（层级 + 错误码 + 根因短文本 + 结构明细）
                            await self._audit.record_attempt(AttemptRecord(
                                call_id=req.request_id,
                                attempt_no=attempt_seq,
                                provider=entry.provider.name,
                                model=entry.model,
                                layer_failed=err.layer.value,
                                error_code=err.code.value,
                                error_message=err.message,
                                error_detail=err_detail,
                                latency_ms=int((time.monotonic() - attempt_started) * 1000),
                            ))
                            # 每跳失败留 warning：根因 detail 只进受控日志与审计，不外发客户端
                            logger.warning(
                                "attempt failed: code=%s provider=%s model=%s request_id=%s detail=%s",
                                err.code.value, entry.provider.name, entry.model, req.request_id, err.detail or None,
                            )
                            if retry.should_retry(err, attempt):
                                delay = retry.next_delay(attempt, err)  # 退避按当前失败序号计算，与预算检查口径一致
                                attempt += 1
                                await asyncio.sleep(delay)
                                continue
                            if err.fallbackable:
                                break  # 换链上下一端点
                            raise
                        finally:
                            if provider_slot is not None:
                                provider_slot.release()  # 供应商槽按尝试粒度持有，尝试结束即释放
                finally:
                    # 统一出口：无论成功/失败/fallback，本端点的 Trace 与指标必落一份
                    await self._record_trace(
                        req=req,
                        entry=entry,
                        timer=timer,
                        terminal=terminal,
                        usage=last_usage,
                        finish_reason=finish_reason,
                        validation_state=validation_state,
                        err_code=err_code,
                        err_detail=err_detail,
                        provider_request_id=provider_request_id,
                        retry_count=attempt - 1,
                        chain=chain,
                        content="".join(accumulated) if accumulated else None,
                        reasoning_content="".join(reasoning_parts) if reasoning_parts else None,
                        run_id=run_id,
                        step_id=step_id,
                        prompt_info=prompt_info,
                        semantic_ruleset=semantic_ruleset,
                        semantic_violations=semantic_violations,
                    )

            # 链耗尽：重试与 fallback 全部失败
            raise DomainError(
                ErrorCode.ALL_PROVIDERS_EXHAUSTED,
                f"All endpoints exhausted for alias '{req.requested_model}'.",
                layer=Layer.PROVIDER,
                detail={
                    "fallback_chain": chain.walked,
                    "last_error": (
                        {
                            "code": last_err.code.value,
                            "message": last_err.message,
                            "detail": last_err.detail or None,  # 原始根因随耗尽错误传递（仅日志/审计可读）
                        }
                        if last_err else None
                    ),
                },
            )
        finally:
            slot.release()  # 并发槽生命周期 = 整个流
