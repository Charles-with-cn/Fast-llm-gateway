"""GET /v1/models 测试：别名列举与上游信息隐藏。"""
from __future__ import annotations

import httpx
import pytest

from fast_llm_gateway.api.deps import get_config
from fast_llm_gateway.core.config import AliasCfg, GatewayConfig
from fast_llm_gateway.main import app
from fast_llm_gateway.middleware.auth import ApiKeyVerifier


def _fake_cfg() -> GatewayConfig:
    """构造最小假配置：两个别名，端点引用故意含上游真实模型名（验证不外泄）。"""
    return GatewayConfig.model_construct(
        providers=[],
        aliases={
            "agent-fast": AliasCfg.model_construct(primary="openai/glm-4.6"),
            "agent-pro": AliasCfg.model_construct(primary="moonshot/k3.1-pro"),
        },
    )


@pytest.fixture
async def client():
    """测试客户端：override 假配置 + 免鉴权装配（env 模式无 Key 放行）。"""
    app.dependency_overrides[get_config] = _fake_cfg
    app.state.api_key_verifier = ApiKeyVerifier()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def test_models_lists_aliases(client):
    """验证列出全部逻辑别名：200，data 两条，id/object/owned_by/created 字段正确。"""
    resp = await client.get("/v1/models")
    assert resp.status_code == 200
    body = resp.json()
    assert body["object"] == "list"
    assert len(body["data"]) == 2
    by_id = {item["id"]: item for item in body["data"]}
    assert set(by_id) == {"agent-fast", "agent-pro"}
    for item in by_id.values():
        assert item["object"] == "model"
        assert item["owned_by"] == "fast-llm-gateway"
        assert isinstance(item["created"], int)


async def test_models_hides_upstream(client):
    """验证响应不暴露上游真实模型名与供应商名。"""
    resp = await client.get("/v1/models")
    assert resp.status_code == 200
    assert "glm-4.6" not in resp.text
    assert "k3.1-pro" not in resp.text
    assert "openai" not in resp.text
    assert "moonshot" not in resp.text
