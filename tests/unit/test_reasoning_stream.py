"""推理流支持回归：ReasoningDelta 解析/出站编码/TTFT 语义/collect 忽略/reasoning 死字段清理/traces 思维链留痕。"""
from __future__ import annotations

import json

import httpx
import pytest

from fast_llm_gateway.audit.logger import AuditLogger

from fast_llm_gateway.api.normalizers import chat_completions as chat_norm
from fast_llm_gateway.core.config import CapabilitiesCfg
from fast_llm_gateway.core.config import EndpointCfg, ProviderCfg
from fast_llm_gateway.domain.capabilities import ApiShape, Capabilities
from fast_llm_gateway.domain.errors import DomainError, ErrorCode, Layer
from fast_llm_gateway.domain.events import (
    ContentDelta,
    Done,
    ErrorEvent,
    MessageStart,
    ReasoningDelta,
    TerminalState,
)
from fast_llm_gateway.domain.messages import ChatRequest, Message, Role, Usage
from fast_llm_gateway.domain.events import UsageEvent
from fast_llm_gateway.gateway.streaming import StreamTerminal, gate_stream
from fast_llm_gateway.providers.base import collect
from fast_llm_gateway.providers.openai_compatible import OpenAICompatibleAdapter


def _sse(lines: list[str]) -> bytes:
    """把若干 data 载荷编码为 SSE 字节流。"""
    return "".join(f"data: {line}\n\n" for line in lines).encode("utf-8")


def _make_adapter(handler) -> OpenAICompatibleAdapter:  # type: ignore[no-untyped-def]
    """用 MockTransport 构造 Adapter（零真实网络；NONEXISTENT_KEY 由 conftest 默认注入）。"""
    caps = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS], streaming=True)
    provider = ProviderCfg(
        name="fake-a", base_url="http://fake", api_key_env="NONEXISTENT_KEY",
        endpoints=[EndpointCfg(model="model-x")],
    )
    return OpenAICompatibleAdapter(
        name="fake-a/model-x", capabilities=caps, provider=provider, model="model-x",
        transport=httpx.MockTransport(handler),
    )


def _req() -> ChatRequest:
    """构造最小 Chat 领域请求。"""
    return ChatRequest(
        request_id="req_reasoning",
        requested_model="agent-fast",
        messages=[Message(role=Role.USER, content="hi")],
    )


async def test_adapter_parses_reasoning_chunk():
    """验证 Adapter 解析 reasoning_content：先产 ReasoningDelta 后产 ContentDelta，思维链与回答分流。"""
    body = _sse([
        json.dumps({"choices": [{"delta": {"reasoning_content": "hmm"}}]}),
        json.dumps({"choices": [{"delta": {"content": "hi"}}]}),
        "[DONE]",
    ])
    adapter = _make_adapter(lambda request: httpx.Response(200, content=body))
    events = [event async for event in adapter.chat_stream(_req())]
    kinds = [type(event) for event in events]
    assert kinds == [MessageStart, ReasoningDelta, ContentDelta, Done]  # [DONE] 无 finish chunk 时合成终结事件
    assert events[1].text == "hmm" and events[2].text == "hi"


async def test_to_sse_encodes_reasoning_delta():
    """验证 to_sse 出站编码：ReasoningDelta → delta.reasoning_content 字段且 content 为 null。"""

    async def stream():  # type: ignore[no-untyped-def]
        """仅含一段思维链的事件流。"""
        yield ReasoningDelta(text="thinking...")

    frames = [frame async for frame in chat_norm.to_sse(stream())]
    payload = json.loads(frames[0][len("data: "):])
    delta = payload["choices"][0]["delta"]
    assert delta["reasoning_content"] == "thinking..."
    assert delta["content"] is None


async def test_gate_stream_reasoning_counts_as_alive():
    """验证思维链=存活信号：首个 ReasoningDelta 打点 TTFT 并锁端点，后续 DomainError 转 ErrorEvent 而非上抛。"""
    ttft: list[float] = []

    async def stream():  # type: ignore[no-untyped-def]
        """先思维链后失败的假流。"""
        yield ReasoningDelta(text="hmm")
        raise DomainError(ErrorCode.TIMEOUT, "read timeout", layer=Layer.TRANSPORT)

    terminal = StreamTerminal()
    events = [
        event
        async for event in gate_stream(stream(), 30.0, terminal, on_ttft=ttft.append)
    ]
    assert len(ttft) == 1                       # 思维链触发 TTFT 打点（不超时误杀）
    assert isinstance(events[0], ReasoningDelta)
    assert isinstance(events[-1], ErrorEvent)   # 端点已锁：失败降级为 error 事件
    assert events[-1].code == "timeout"
    assert terminal.state is TerminalState.FAILED


async def test_collect_ignores_reasoning():
    """验证 collect 聚合忽略思维链：AssistantResult.content 只含回答文本。"""

    async def stream():  # type: ignore[no-untyped-def]
        """思维链 + 回答混合的事件流。"""
        yield MessageStart(resolved_model="fake-a/model-x")
        yield ReasoningDelta(text="let me think")
        yield ContentDelta(text="answer")
        yield UsageEvent(usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2))
        yield Done(finish_reason="stop")

    result = await collect(stream())
    assert result.message.content == "answer"


def test_reasoning_config_field_removed():
    """验证 reasoning 死字段已删除：YAML 残留按 extra=ignore 策略静默丢弃，Capabilities 不再持有该字段。"""
    cfg = CapabilitiesCfg(reasoning=True)  # type: ignore[call-arg]  # 历史配置残留：静默忽略
    assert "reasoning" not in cfg.model_dump()
    caps = Capabilities(api_shapes=[ApiShape.CHAT_COMPLETIONS])
    assert not hasattr(caps, "reasoning")


def _reasoning_script(reasoning: str, answer: str) -> list:
    """构造思维链 + 回答混合的事件脚本（Fake Adapter 用）。"""
    return [
        MessageStart(resolved_model="fake-a/model-x"),
        ReasoningDelta(text=reasoning),
        ContentDelta(text=answer),
        UsageEvent(usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2)),
        Done(finish_reason="stop"),
    ]


async def test_trace_records_reasoning_separately(make_engine, make_entry, chat_req, no_real_wait):
    """验证思维链独立落 traces：reasoning_content 为聚合思维链，content 仅含回答（互不混入）。"""
    engine, repo, _ = make_engine([make_entry("fake-a/model-x", [_reasoning_script("hmm think", "answer")])])
    await engine.chat(chat_req)
    trace = repo.records[0]
    assert trace.reasoning_content == "hmm think"
    assert trace.content == "answer"


async def test_reasoning_content_store_none(make_engine, make_entry, chat_req, test_cfg, no_real_wait):
    """验证 store_content=none 档：思维链与回答同样不落库（均为 None）。"""
    engine, repo, _ = make_engine([make_entry("fake-a/model-x", [_reasoning_script("hmm", "answer")])])
    cfg, _ = test_cfg
    engine._audit = AuditLogger(cfg.audit.model_copy(update={"store_content": "none"}), repo)
    await engine.chat(chat_req)
    trace = repo.records[0]
    assert trace.reasoning_content is None
    assert trace.content is None


async def test_reasoning_content_masked(make_engine, make_entry, chat_req, no_real_wait):
    """验证 masked 档（默认）：思维链中的 sk-* 密钥模式被脱敏为 ***。"""
    engine, repo, _ = make_engine([
        make_entry("fake-a/model-x", [_reasoning_script("use key sk-abcdef123 to call", "answer")])
    ])
    await engine.chat(chat_req)
    trace = repo.records[0]
    assert "sk-abcdef123" not in trace.reasoning_content
    assert "***" in trace.reasoning_content
