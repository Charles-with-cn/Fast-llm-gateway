"""错误即协议：Router、Loop 与客户端基于本模块的稳定语义决策。"""
from __future__ import annotations

from enum import StrEnum


class Layer(StrEnum):
    """错误发生的层级。REQUEST 为 API 边界校验，其余对应四层调用成功校验。"""

    REQUEST = "request"        # API 边界校验（语法/词汇/能力三级漏斗）
    TRANSPORT = "transport"    # L1：DNS、超时、连接中断
    PROVIDER = "provider"      # L2：429、5xx、认证失败
    PROTOCOL = "protocol"      # L3：缺 choices、未知事件、畸形 chunk
    SEMANTIC = "semantic"      # L4：Schema 与业务规则校验


class Stage(StrEnum):
    """调用生命周期阶段（观测维度）：排障时按阶段聚合，比 Layer 更细。

    与 Layer 分工：Layer（L1~L4/REQUEST）驱动弹性语义（retryable/fallbackable），
    Stage 只用于审计与指标，不影响重试决策。
    """

    AUTH = "auth"                        # 认证：API Key 无效、租户禁用（不重试）
    VALIDATE = "validate"                # 请求校验：参数非法、Schema 缺失（修正请求后再试）
    PROMPT = "prompt"                    # Prompt 渲染：缺变量、超预算（修正后再试）
    ROUTE = "route"                      # 能力路由：无兼容模型（配置变化后再试）
    QUEUE = "queue"                      # 排队：并发已满、预算不足（拒绝，不排队等待）
    CONNECT = "connect"                  # 建立连接：网络抖动、短暂 5xx（有限重试）
    TTFT = "ttft"                        # 等待首 Token：429、超时、过载（有限重试或 Fallback）
    GENERATION = "generation"            # 持续生成：连接中断（不盲目重新生成）
    VALIDATE_OUTPUT = "validate_output"  # 输出校验：JSON/Schema 错误（有限修复）
    BILLING = "billing"                  # 记账：成本/审计写入（失败降级 warning，不影响请求）


class ErrorCode(StrEnum):
    """稳定错误码。每一项语义固定，客户端可据此决策。"""

    # ---- request 阶段（API 边界拒绝，未发任何上游请求） ----
    INVALID_REQUEST = "invalid_request"                # 参数类型/取值非法
    UNSUPPORTED_PARAMETER = "unsupported_parameter"    # 请求含网关不支持的字段（全量列出）
    UNSUPPORTED_CAPABILITY = "unsupported_capability"  # 字段合法但 Provider 链无能力满足
    UNKNOWN_MODEL_ALIAS = "unknown_model_alias"        # model 未命中别名注册表
    PROMPT_CONFLICT = "prompt_conflict"                  # prompt 与 messages 同传，两套内容来源冲突
    PROMPT_NOT_FOUND = "prompt_not_found"                # name+version 未命中模板注册表
    PROMPT_VARIABLE_INVALID = "prompt_variable_invalid"  # 输入变量缺失/超长/类型不符，或渲染缺变量
    PROMPT_CONTEXT_EXCEEDED = "prompt_context_exceeded"  # 渲染结果超 Bundle 的 context 预算
    INVALID_API_KEY = "invalid_api_key"                    # 网关鉴权失败：Key 无效或租户禁用
    CONCURRENCY_LIMIT = "concurrency_limit"                # 并发/限流已满（排队阶段拒绝，不等待）
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"          # 同幂等键不同请求指纹（409 拒绝）
    IDEMPOTENCY_STREAM_UNSUPPORTED = "idempotency_stream_unsupported"  # 流式不支持幂等键（重放属 Harness Run 域）
    # ---- L1 Transport：HTTP 请求未完整返回 ----
    DNS_ERROR = "dns_error"          # DNS 解析失败
    CONNECT_ERROR = "connect_error"  # 连接建立失败/连接中断
    TIMEOUT = "timeout"              # 连接或读取超时
    UPSTREAM_TRUNCATED = "upstream_truncated"  # 流式响应无终结事件提前耗尽（断流）
    # ---- L2 Provider：供应商未接受/未执行请求 ----
    AUTH_FAILED = "auth_failed"      # 401/403 认证失败
    RATE_LIMITED = "rate_limited"    # 429 限流（尊重 Retry-After）
    PROVIDER_5XX = "provider_5xx"    # 供应商 5xx
    PROVIDER_ERROR = "provider_error"  # 供应商其他错误
    UPSTREAM_4XX = "upstream_4xx"      # 上游业务拒绝（4xx）：请求对上游非法，本网关无过错，透传 400
    # ---- L3 Protocol：响应无法映射到内部协议 ----
    MISSING_CHOICES = "missing_choices"    # 响应缺少 choices
    MALFORMED_CHUNK = "malformed_chunk"    # 流式 chunk 畸形/不可解析
    UNKNOWN_EVENT = "unknown_event"        # 未知事件类型
    # ---- L4 Semantic：输出不满足 Schema 与业务规则 ----
    SCHEMA_VIOLATION = "schema_violation"            # 输出违反声明的 Schema
    BUSINESS_RULE_VIOLATION = "business_rule_violation"  # 违反业务规则（如工具参数越权）
    # ---- 网关级 ----
    ALL_PROVIDERS_EXHAUSTED = "all_providers_exhausted"  # 重试与 fallback 链全部耗尽
    INTERNAL = "internal"                              # 网关内部错误


# 内部错误码 → (HTTP 状态码, OpenAI 兼容 type)
ERROR_HTTP_MAP: dict[ErrorCode, tuple[int, str]] = {
    ErrorCode.INVALID_REQUEST: (400, "invalid_request_error"),
    ErrorCode.UNSUPPORTED_PARAMETER: (400, "invalid_request_error"),
    ErrorCode.UNSUPPORTED_CAPABILITY: (400, "invalid_request_error"),
    ErrorCode.UNKNOWN_MODEL_ALIAS: (400, "invalid_request_error"),
    ErrorCode.PROMPT_CONFLICT: (400, "invalid_request_error"),
    ErrorCode.PROMPT_NOT_FOUND: (400, "invalid_request_error"),
    ErrorCode.PROMPT_VARIABLE_INVALID: (400, "invalid_request_error"),
    ErrorCode.PROMPT_CONTEXT_EXCEEDED: (400, "invalid_request_error"),
    ErrorCode.INVALID_API_KEY: (401, "invalid_request_error"),
    ErrorCode.CONCURRENCY_LIMIT: (429, "rate_limit_error"),
    ErrorCode.IDEMPOTENCY_CONFLICT: (409, "invalid_request_error"),
    ErrorCode.IDEMPOTENCY_STREAM_UNSUPPORTED: (400, "invalid_request_error"),
    ErrorCode.AUTH_FAILED: (502, "provider_error"),
    ErrorCode.RATE_LIMITED: (429, "rate_limit_error"),
    ErrorCode.PROVIDER_5XX: (502, "provider_error"),
    ErrorCode.PROVIDER_ERROR: (502, "provider_error"),
    ErrorCode.UPSTREAM_4XX: (400, "invalid_request_error"),  # 上游 4xx 对客户端透传为请求非法
    ErrorCode.DNS_ERROR: (502, "provider_error"),
    ErrorCode.CONNECT_ERROR: (502, "provider_error"),
    ErrorCode.TIMEOUT: (504, "provider_error"),
    ErrorCode.UPSTREAM_TRUNCATED: (502, "provider_error"),
    ErrorCode.MISSING_CHOICES: (502, "provider_error"),
    ErrorCode.MALFORMED_CHUNK: (502, "provider_error"),
    ErrorCode.UNKNOWN_EVENT: (502, "provider_error"),
    ErrorCode.SCHEMA_VIOLATION: (502, "provider_error"),
    ErrorCode.BUSINESS_RULE_VIOLATION: (422, "invalid_request_error"),
    ErrorCode.ALL_PROVIDERS_EXHAUSTED: (502, "provider_error"),
    ErrorCode.INTERNAL: (500, "internal_error"),
}

# 可重试错误集合：仅在首个 chunk 发给客户端之前允许重试。
# 语义：L1 传输失败与 L2 的限流/5xx 属于临时性故障，同 Provider 重发可能成功。
RETRYABLE: set[ErrorCode] = {
    ErrorCode.DNS_ERROR,
    ErrorCode.CONNECT_ERROR,
    ErrorCode.TIMEOUT,
    ErrorCode.UPSTREAM_TRUNCATED,
    ErrorCode.RATE_LIMITED,
    ErrorCode.PROVIDER_5XX,
}

# 可 fallback 错误集合：重试耗尽或不可重试时，切换链上下一 Provider。
# 语义 = 全部可重试错误 + 认证失败（换 Provider 即换凭证）+ L3 协议错误
# （响应无法映射，重发同一 Provider 无意义，但其他 Provider 可能正常）。
# 注意：L4 语义错误与 request 阶段拒绝不在此列，fallback 无意义。
FALLBACKABLE: set[ErrorCode] = RETRYABLE | {
    ErrorCode.AUTH_FAILED,
    ErrorCode.MISSING_CHOICES,
    ErrorCode.MALFORMED_CHUNK,
    ErrorCode.UNKNOWN_EVENT,
}


class DomainError(Exception):
    """唯一内部错误协议。

    信息分级规则：
    - message：客户端可见，稳定且最小（如 "Provider rate limited"），不得含内部细节
    - detail：仅内部（原始错误体、堆栈、供应商响应），只进受控日志与审计，永不外发
    - stage：生命周期阶段（观测维度）；layer：校验层级（弹性语义维度）
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        layer: Layer,
        detail: dict | None = None,
        retry_after: float | None = None,
        unsupported_params: list[str] | None = None,
        capability: str | None = None,
        stage: Stage | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.layer = layer
        self.message = message
        self.detail = detail or {}
        self.retry_after = retry_after
        self.unsupported_params = unsupported_params
        self.capability = capability
        self.stage = stage

    @property
    def retryable(self) -> bool:
        """是否允许同 Provider 重试。"""
        return self.code in RETRYABLE

    @property
    def fallbackable(self) -> bool:
        """是否允许切换到 fallback 链下一 Provider。"""
        return self.code in FALLBACKABLE

    def to_openai_body(self, request_id: str) -> tuple[int, dict]:
        """翻译为 OpenAI 兼容错误体，附带 request_id 与拒绝明细。"""
        status, oai_type = ERROR_HTTP_MAP[self.code]
        error: dict = {
            "type": oai_type,
            "code": self.code.value,
            "message": self.message,
            "request_id": request_id,
        }
        if self.unsupported_params:
            error["unsupported_params"] = self.unsupported_params
        if self.capability:
            error["capability"] = self.capability
        return status, {"error": error}


class CapabilityExhaustedError(DomainError):
    """能力全拒专用错误：携带被丢弃的 RouteDecision（供引擎落库，可解释性不丢）。

    外部行为（错误码/message/HTTP 状态）与 DomainError 完全一致，仅多携带决策记录。
    """

    def __init__(self, *args, route_decision=None, **kwargs) -> None:  # type: ignore[no-untyped-def]
        """以 DomainError 参数 + route_decision 初始化。"""
        super().__init__(*args, **kwargs)
        self.route_decision = route_decision
