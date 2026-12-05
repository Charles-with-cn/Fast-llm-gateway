"""主动健康探测器：熔断期间按间隔探测端点活性，结果喂状态机探测专用入口。

资源边界：独立 httpx.AsyncClient，不走 Adapter、不走许可控制、不写审计；
无熔断端点时 tick 空转零网络请求；探测按 provider 去重（/models 为供应商级探活）。
"""
from __future__ import annotations

import asyncio
import logging
import os

import httpx

from ..core.config import ProbeCfg, ProviderCfg
from .health import HealthTracker

logger = logging.getLogger(__name__)


class HealthProber:
    """主动健康探测器：熔断端点的活性探针（GET /models 零推理费用）。"""

    def __init__(
        self,
        health: HealthTracker,
        providers: list[ProviderCfg],
        cfg: ProbeCfg,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """以健康追踪器、providers 配置与探测参数初始化；client 可注入（测试）。"""
        self._health = health
        self._providers = {p.name: p for p in providers}
        self._cfg = cfg
        self._client = client or httpx.AsyncClient()
        self._owns_client = client is None  # 仅关闭自建 client

    async def run(self) -> None:
        """探测主循环：每 interval_seconds 一个 tick；取消时退出。"""
        while True:
            await asyncio.sleep(self._cfg.interval_seconds)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("health probe tick failed", exc_info=True)  # 单 tick 失败不中断循环

    async def tick(self) -> None:
        """单轮探测：无熔断端点空转零请求；否则按 provider 去重逐活探测并回执。"""
        open_ids = self._health.open_circuits()
        if not open_ids:
            return
        provider_names = {endpoint_id.split("/", 1)[0] for endpoint_id in open_ids}
        for provider_name in sorted(provider_names):
            ok = await self._probe(provider_name)
            for endpoint_id in open_ids:
                if endpoint_id.split("/", 1)[0] == provider_name:
                    self._health.of(endpoint_id).record_probe(ok)

    async def _probe(self, provider_name: str) -> bool:
        """探测单个 provider：GET {base_url}/models，2xx 为存活；异常/超时/非 2xx 为失败。"""
        provider = self._providers.get(provider_name)
        if provider is None:
            return False  # 配置缺失按失败处理
        api_key = os.environ.get(provider.api_key_env, "")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            resp = await self._client.get(
                f"{provider.base_url}/models",
                headers=headers,
                timeout=self._cfg.timeout,
            )
            return 200 <= resp.status_code < 300
        except httpx.HTTPError:
            return False

    async def aclose(self) -> None:
        """关闭自建 HTTP client（注入的 client 由注入方管理）。"""
        if self._owns_client:
            await self._client.aclose()
