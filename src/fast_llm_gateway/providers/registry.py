"""端点注册表：合并 provider 默认能力与端点覆盖，产出端点粒度的注册条目。"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..core.config import CapabilitiesCfg, GatewayConfig, PriceEntry, ProviderCfg
from ..domain.capabilities import ApiShape, Capabilities
from .base import ModelAdapter


@dataclass
class EndpointEntry:
    """端点注册条目：Router 路由决策的基本单元。"""

    id: str                     # 端点 id，如 openai/gpt-4o-mini，与 resolved_model 规范一致
    provider: ProviderCfg
    model: str
    capabilities: Capabilities
    priority: int
    blended_cost: float         # 混合成本=(输入+输出价)/2，评分输入
    adapter: ModelAdapter
    prices: list[PriceEntry] = field(default_factory=list)  # 历史价格表（升序），计费取价依据


def _merge_capabilities(base: CapabilitiesCfg, override: CapabilitiesCfg) -> Capabilities:
    """端点级字段非空则覆盖 provider 级默认值，产出领域能力矩阵。

    base/override 的 None 字段一律剔除（None 表示"未声明"），由领域 Capabilities 默认值兜底。
    """
    merged = {k: v for k, v in base.model_dump().items() if v is not None}
    for field_name, value in override.model_dump().items():
        if value is not None:
            merged[field_name] = value
    if not merged.get("api_shapes"):
        merged["api_shapes"] = [ApiShape.CHAT_COMPLETIONS]
    return Capabilities.model_validate(merged)


class EndpointRegistry:
    """Router 按能力匹配的数据源，绝不按名称匹配。"""

    def __init__(self, entries: dict[str, EndpointEntry]) -> None:
        self._entries = entries

    @staticmethod
    def _latest_cost(ep) -> float:  # type: ignore[no-untyped-def]
        """取最新生效价格条目的混合成本（输入+输出均价），无价格表返回 0。"""
        if not ep.prices:
            return 0.0
        latest = ep.prices[-1]  # prices 已升序校验，末条即最新生效
        return (latest.input_per_1m + latest.output_per_1m) / 2

    @classmethod
    def from_config(cls, cfg: GatewayConfig, transport_factory=None) -> EndpointRegistry:  # type: ignore[no-untyped-def]
        """从配置装配注册表：合并能力、计算混合成本、构造端点 Adapter。

        transport_factory：测试注入用传输工厂（endpoint_id → httpx transport），生产为 None。
        """
        from .openai_compatible import OpenAICompatibleAdapter  # 延迟 import 避免循环

        entries: dict[str, EndpointEntry] = {}
        for provider in cfg.providers:
            for ep in provider.endpoints:
                if not ep.active:
                    continue  # 未激活端点不参与路由（active 是 Eval 结论的唯一开关）
                endpoint_id = f"{provider.name}/{ep.model}"
                caps = _merge_capabilities(provider.capabilities, ep.capabilities)
                entries[endpoint_id] = EndpointEntry(
                    id=endpoint_id,
                    provider=provider,
                    model=ep.model,
                    capabilities=caps,
                    priority=ep.priority,
                    blended_cost=cls._latest_cost(ep),
                    adapter=OpenAICompatibleAdapter(
                        name=endpoint_id,
                        capabilities=caps,
                        provider=provider,
                        model=ep.model,
                        transport=transport_factory(endpoint_id) if transport_factory else None,
                    ),
                    prices=ep.prices,
                )
        return cls(entries)

    def get(self, endpoint_id: str) -> EndpointEntry:
        """按端点 id 取注册条目。"""
        return self._entries[endpoint_id]
