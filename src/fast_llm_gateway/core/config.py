"""配置模型：config.yaml 的加载、启动校验与 policy_version 生成。

配置重启生效：进程生命周期内不可变，启动校验失败拒绝启动。
"""
from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..domain.capabilities import ApiShape, JsonSchemaSupport, SystemMessageSupport, TokenParam


class CapabilitiesCfg(BaseModel):
    """能力声明配置：provider 级为默认值，端点级覆盖。所有字段 Optional 以区分"未声明"。"""

    api_shapes: list[ApiShape] | None = None
    streaming: bool | None = None         # 是否支持流式输出
    token_param: TokenParam | None = None
    json_schema: JsonSchemaSupport | None = None
    tools: bool | None = None
    parallel_tools: bool | None = None
    vision: bool | None = None
    system_message: SystemMessageSupport | None = None
    reasoning: bool | None = None
    context_window: int | None = None


class PriceEntry(BaseModel):
    """价格条目：按 effective_from 生效；计费按调用发生时间选取，禁止用现价回算历史。"""

    effective_from: date                        # 生效日期
    input_per_1m: float                         # 输入价（每百万 token）
    output_per_1m: float                        # 输出价（每百万 token）
    cached_input_per_1m: float | None = None    # 缓存命中输入价，None 与常规输入同价


class EndpointCfg(BaseModel):
    """端点配置：一个上游真实模型的一次接入声明。"""

    model: str                              # 上游真实模型名
    active: bool = False                    # Eval 结论的唯一开关：判定后人工写入
    priority: int = 0                       # 优先级，评分输入，越大越优先
    prices: list[PriceEntry] = []           # 按 effective_from 升序的历史价格表
    capabilities: CapabilitiesCfg = CapabilitiesCfg()

    @model_validator(mode="after")
    def _prices_ascending(self) -> EndpointCfg:
        """校验价格表按 effective_from 升序，保证按时间取价的确定性。"""
        dates = [p.effective_from for p in self.prices]
        if dates != sorted(dates):
            raise ValueError(f"端点 '{self.model}' 的 prices 必须按 effective_from 升序")
        return self


class ProviderCfg(BaseModel):
    """Provider 配置：连接信息与 provider 级默认能力。"""

    name: str
    base_url: str
    api_key_env: str                        # 环境变量名，密钥不写入配置
    timeout: float = 60.0                   # 单次尝试默认超时（秒）
    capabilities: CapabilitiesCfg = CapabilitiesCfg()  # provider 级默认能力
    endpoints: list[EndpointCfg] = Field(min_length=1)


class RetryCfg(BaseModel):
    """重试策略配置。"""

    max_attempts: int = 3                   # 同一端点最大尝试次数（含首次）
    backoff: Literal["exponential", "fixed"] = "exponential"
    base_delay: float = 0.5                 # 基础退避秒数
    retry_on: list[Literal["L1", "L2"]] = ["L1", "L2"]  # 仅这些层的失败允许重试


class RepairCfg(BaseModel):
    """输出修复策略：结构化校验失败后网关自治修复的边界。"""

    enabled: bool = False   # 是否启用修复；默认关闭，开启即接受网关改写请求的语义
    max_attempts: int = 2   # 最大修复次数，禁止无限重试


class BudgetCfg(BaseModel):
    """请求预算：fallback 判断 429 等待是否超预算的依据。"""

    total_timeout: float = 120.0            # 总时限（秒）
    attempt_timeout: float = 60.0           # 单次尝试超时（秒）
    ttft_timeout: float = 15.0              # 首 token 上限（秒）


class RoutingWeights(BaseModel):
    """路由评分权重：priority/cost/health/latency 四维加权。"""

    priority: float = 0.4
    cost: float = 0.3
    health: float = 0.2
    latency: float = 0.1

    @model_validator(mode="after")
    def _weights_sum_to_one(self) -> RoutingWeights:
        """校验四维权重总和为 1（允许 1e-6 浮点误差）。"""
        total = self.priority + self.cost + self.health + self.latency
        if abs(total - 1.0) > 1e-6:
            raise ValueError("routing weights 总和必须为 1")
        return self


class RuleRefCfg(BaseModel):
    """语义规则集引用：与 PromptRef 同构的策略资产引用，version 显式禁 latest。"""

    model_config = ConfigDict(extra="forbid")

    name: str       # 规则集名称（config/validation 下的目录名）
    version: str    # 规则集版本（目录名；禁 latest，必须显式）


class AliasCfg(BaseModel):
    """逻辑模型别名：路由链、重试、预算与评分策略的绑定。"""

    primary: str                            # 主端点 id：{provider}/{model}
    fallbacks: list[str] = []
    retry: RetryCfg = RetryCfg()
    budget: BudgetCfg = BudgetCfg()
    routing: RoutingWeights = RoutingWeights()
    repair: RepairCfg = RepairCfg()         # 结构化输出修复策略
    semantic_rules: list[RuleRefCfg] = []   # 语义规则集引用（L4 业务规则，空列表不校验）


class ProbeCfg(BaseModel):
    """主动健康探测配置：默认关闭，开启后仅熔断期间生效。"""

    enabled: bool = False          # 探测总开关（默认关闭）
    interval_seconds: float = 10   # 探测间隔（秒）
    timeout: float = 5             # 单次探测超时（秒）


class HealthCfg(BaseModel):
    """健康状态机参数。"""

    window_size: int = 50                   # 滑动窗口大小
    failure_threshold: int = 5              # 连续失败熔断阈值
    cooldown_seconds: float = 30.0          # 熔断冷却期（秒）
    half_open_probes: int = 1               # 半开放行探测数
    probe: ProbeCfg = ProbeCfg()            # 主动探测（默认关闭）


class ProviderLimitCfg(BaseModel):
    """单供应商并发上限：防止向单一供应商堆积连接。"""

    concurrency: int = 50


class TenantLimitCfg(BaseModel):
    """租户默认限额：api_keys 表的 rate_limit 字段可覆盖 rpm。"""

    rpm: int = 60           # 每分钟请求数（令牌桶）
    concurrency: int = 10   # 同时在途请求数


class ModelLimitCfg(BaseModel):
    """模型级限额：TPM 用 token 估算值预先计数（守门口径，非计费）。"""

    tpm: int = 100000       # 每分钟 token 上限


class LimitsCfg(BaseModel):
    """多层并发/限流配置：并发限制比 QPS 更重要——长请求下只限 QPS 会堆积连接。"""

    global_concurrency: int = 200                  # 全局并发槽
    provider: dict[str, ProviderLimitCfg] = {}     # 每供应商并发
    tenant: TenantLimitCfg = TenantLimitCfg()      # 每租户默认
    model: dict[str, ModelLimitCfg] = {}           # 每别名 TPM


class AuditCfg(BaseModel):
    """审计敏感数据策略：内容采样/脱敏/保留期独立配置。"""

    # none=不存内容 / sample=按比例采样 / masked=正则脱敏后存储 / full=原样存储
    store_content: Literal["none", "sample", "masked", "full"] = "masked"
    sample_rate: float = 0.01                                   # 采样比例（sample 档生效）
    mask_patterns: list[str] = [r"sk-[a-zA-Z0-9]+", r"AKIA[0-9A-Z]{16}"]  # 脱敏正则（masked 档生效）
    retention_days: int = 90                                    # 审计数据保留期（天）


class GatewayConfig(BaseModel):
    """网关总配置：providers、别名注册表与全局策略。"""

    providers: list[ProviderCfg]
    aliases: dict[str, AliasCfg]
    health: HealthCfg = HealthCfg()
    audit: AuditCfg = AuditCfg()
    limits: LimitsCfg = LimitsCfg()
    rate_limit_rpm: int = 60
    validation_path: str = "config/validation"  # 业务规则集根目录（L4 规则引擎）

    @model_validator(mode="after")
    def _validate_references(self) -> GatewayConfig:
        """校验别名引用的端点存在且已激活（active=true），否则拒绝启动。"""
        active_ids = {
            f"{p.name}/{e.model}"
            for p in self.providers
            for e in p.endpoints
            if e.active
        }
        for alias_name, alias in self.aliases.items():
            for ref in [alias.primary, *alias.fallbacks]:
                if ref not in active_ids:
                    raise ValueError(
                        f"别名 '{alias_name}' 引用的端点 '{ref}' 不存在或未激活(active=false)"
                    )
        return self


def load_config(path: str | Path) -> tuple[GatewayConfig, str]:
    """加载 config.yaml 并生成 policy_version，返回 (配置, policy_version)。

    policy_version = 配置内容的 sha256 前 16 位，随每条 route_decisions 记录，
    支持 Eval 回放时定位当时生效的策略版本。校验失败抛异常，拒绝启动。
    """
    raw = Path(path).read_bytes()
    policy_version = f"sha256:{hashlib.sha256(raw).hexdigest()[:16]}"
    data = yaml.safe_load(raw)
    return GatewayConfig.model_validate(data), policy_version
