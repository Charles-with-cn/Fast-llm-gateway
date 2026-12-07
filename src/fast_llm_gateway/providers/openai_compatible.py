"""OpenAI-compatible Adapter：协议翻译与响应归一化，零业务策略。

禁止自主重试（httpx 默认不重试，且本类不实现任何重试循环，重试归 Gateway）；
超时使用 provider 配置的单次尝试超时，由 Gateway 预算语义约束。
"""
from __future__ import annotations

import json
import os
from typing import AsyncIterator

import httpx

from ..core.config import ProviderCfg
from ..domain.capabilities import Capabilities
from ..domain.errors import DomainError, ErrorCode, Layer, Stage
from ..domain.events import (
    ContentDelta,
    Done,
    MessageStart,
    ReasoningDelta,
    StreamEvent,
    ToolCallDelta,
    UsageEvent,
)
from ..domain.messages import (
    ChatRequest,
    ImageContent,
    Message,
    ResponsesRequest,
    TextContent,
    Usage,
)

# 供应商 finish_reason → 内部归一化映射
_FINISH_MAP = {
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "content_filter",
}

# 客户端可见文案表：固定、最小、不含供应商内部细节
_CLIENT_MESSAGES = {
    ErrorCode.AUTH_FAILED: "Provider authentication failed.",
    ErrorCode.RATE_LIMITED: "Provider rate limited.",
    ErrorCode.PROVIDER_5XX: "Provider temporarily unavailable.",
    ErrorCode.PROVIDER_ERROR: "Provider returned an error.",
}


class OpenAICompatibleAdapter:
    """OpenAI 兼容端点适配器：Chat Completions 形态的协议翻译。"""

    def __init__(
        self,
        name: str,
        capabilities: Capabilities,
        provider: ProviderCfg,
        model: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """初始化端点适配器。

        transport：测试注入点——契约测试传 httpx.MockTransport，生产传 None 走真实网络。
        """
        self.name = name                    # 端点 id：{provider}/{model}
        self.capabilities = capabilities
        self._provider = provider
        self._model = model
        # 密钥从环境变量读取，不落日志与审计；缺失时不构建非法 Authorization 头（调用时前置报错）
        self._api_key = os.environ.get(provider.api_key_env, "")
        self._client = httpx.AsyncClient(
            base_url=provider.base_url,
            headers={"Authorization": f"Bearer {self._api_key}"} if self._api_key else {},
            timeout=provider.timeout,
            transport=transport,
        )

    def _ensure_api_key(self) -> None:
        """调用前校验 API Key：空/缺失时直接报出缺失的环境变量名。

        错误码选 AUTH_FAILED：不在 RETRYABLE（配置事故重试无意义），
        在 FALLBACKABLE（换 Provider 即换凭证，fallback 语义成立）。
        """
        if not self._api_key:
            raise DomainError(
                ErrorCode.AUTH_FAILED,
                f"provider API key env '{self._provider.api_key_env}' is not set or empty.",
                layer=Layer.PROVIDER,
            )

    async def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Chat 形态调用：按端点能力声明动态选择流式/非流式上游请求。"""
        if self.capabilities.streaming:
            async for event in self._chat_stream_sse(req):
                yield event
        else:
            async for event in self._chat_once(req):
                yield event

    async def responses_stream(self, req: ResponsesRequest) -> AsyncIterator[StreamEvent]:
        """Responses 形态流式调用（尚未实现）。"""
        raise NotImplementedError("Responses 形态适配随该形态端点接入时实现")
        yield  # pragma: no cover - 保持异步生成器形态

    async def _chat_stream_sse(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        """流式端点：SSE 增量解析路径，逐 chunk 归一化为标准事件。"""
        self._ensure_api_key()
        payload = self._to_provider_payload(req)
        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    raise self._classify_http_error(resp.status_code, body, resp.headers)
                yield MessageStart(
                    resolved_model=self.name,
                    provider_request_id=resp.headers.get("x-request-id"),
                )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue  # 跳过注释/空行等非数据行
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise DomainError(
                            ErrorCode.MALFORMED_CHUNK,
                            "Malformed SSE chunk.",
                            layer=Layer.PROTOCOL,
                            stage=Stage.GENERATION,
                            detail={"line": data[:200]},  # 原始行摘要只进内部
                        ) from exc
                    if "choices" not in chunk and "usage" not in chunk:
                        raise DomainError(
                            ErrorCode.UNKNOWN_EVENT,
                            "Unknown event structure.",
                            layer=Layer.PROTOCOL,
                            stage=Stage.GENERATION,
                            detail={"summary": data[:200]},  # 事件摘要只进内部
                        )
                    async for event in self._chunk_to_events(chunk):
                        yield event
        except httpx.TimeoutException as exc:
            raise DomainError(ErrorCode.TIMEOUT, str(exc), layer=Layer.TRANSPORT) from exc
        except httpx.ConnectError as exc:
            raise DomainError(ErrorCode.CONNECT_ERROR, str(exc), layer=Layer.TRANSPORT) from exc
        except httpx.HTTPError as exc:
            # 其余传输异常（LocalProtocolError/ReadError/RemoteProtocolError 等）统一归一化为传输层错误
            raise DomainError(ErrorCode.CONNECT_ERROR, str(exc), layer=Layer.TRANSPORT) from exc
        except DomainError:
            raise  # 已归一化的领域错误（畸形 chunk / 未知事件等）原样上抛
        except Exception as exc:
            # 兜底：Adapter 出口不变量——只允许 StreamEvent 或 DomainError；未知异常归为 provider 层错误
            raise DomainError(
                ErrorCode.PROVIDER_ERROR,
                f"unexpected adapter error: {exc}",
                layer=Layer.PROVIDER,
            ) from exc

    async def _chat_once(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        """非流式端点：单次请求 + 事件合成；该端点 TTFT≈总延迟，统计时标注来源。"""
        self._ensure_api_key()
        payload = self._to_provider_payload(req)
        payload["stream"] = False
        payload.pop("stream_options", None)
        try:
            resp = await self._client.post("/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise DomainError(ErrorCode.TIMEOUT, str(exc), layer=Layer.TRANSPORT) from exc
        except httpx.ConnectError as exc:
            raise DomainError(ErrorCode.CONNECT_ERROR, str(exc), layer=Layer.TRANSPORT) from exc
        except httpx.HTTPError as exc:
            # 其余传输异常（LocalProtocolError/ReadError 等）统一归一化为传输层错误
            raise DomainError(ErrorCode.CONNECT_ERROR, str(exc), layer=Layer.TRANSPORT) from exc
        except Exception as exc:
            # 兜底：Adapter 出口不变量——只允许 StreamEvent 或 DomainError；未知异常归为 provider 层错误
            raise DomainError(
                ErrorCode.PROVIDER_ERROR,
                f"unexpected adapter error: {exc}",
                layer=Layer.PROVIDER,
            ) from exc
        if resp.status_code != 200:
            raise self._classify_http_error(resp.status_code, resp.text[:500], resp.headers)
        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise DomainError(
                ErrorCode.MALFORMED_CHUNK, "Non-JSON response", layer=Layer.PROTOCOL
            ) from exc

        yield MessageStart(
            resolved_model=self.name,
            provider_request_id=resp.headers.get("x-request-id"),
        )
        choices = data.get("choices")
        if not choices:
            raise DomainError(
                ErrorCode.MISSING_CHOICES,
                "Response missing choices.",
                layer=Layer.PROTOCOL,
                stage=Stage.VALIDATE_OUTPUT,
                detail={"summary": json.dumps(data, ensure_ascii=False)[:500]},  # 原始摘要只进内部
            )
        choice = choices[0]
        msg = choice.get("message") or {}
        # 推理模型非流式响应同样携带思维链：解析为 ReasoningDelta（collect 聚合忽略，不外发）
        if msg.get("reasoning_content"):
            yield ReasoningDelta(text=msg["reasoning_content"])
        content = msg.get("content")
        if content:
            yield ContentDelta(text=content)
        for index, tc in enumerate(msg.get("tool_calls") or []):
            function = tc.get("function") or {}
            yield ToolCallDelta(
                index=tc.get("index", index),
                id=tc.get("id"),
                name=function.get("name"),
                arguments_delta=function.get("arguments", ""),
            )
        usage = data.get("usage")
        if usage:
            yield UsageEvent(usage=_parse_usage(usage))
        yield Done(finish_reason=_FINISH_MAP.get(choice.get("finish_reason"), "stop"))

    def _to_provider_payload(self, req: ChatRequest) -> dict:
        """内部统一请求 → 供应商 Chat Completions 请求体。"""
        payload: dict = {
            "model": self._model,
            "messages": [_message_to_openai(m) for m in req.messages],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if req.max_output_tokens is not None:
            # 统一内部字段 → 供应商参数名映射
            payload[self.capabilities.token_param.value] = req.max_output_tokens
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if req.top_p is not None:
            payload["top_p"] = req.top_p
        if req.stop is not None:
            payload["stop"] = req.stop
        if req.seed is not None:
            payload["seed"] = req.seed
        if req.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                        "strict": t.strict,
                    },
                }
                for t in req.tools
            ]
        if req.tool_choice is not None:
            payload["tool_choice"] = req.tool_choice
        if req.parallel_tool_calls is not None:
            payload["parallel_tool_calls"] = req.parallel_tool_calls
        if req.response_format is not None:
            fmt: dict = {"type": req.response_format.type}
            if req.response_format.type == "json_schema" and req.response_format.json_schema:
                fmt["json_schema"] = req.response_format.json_schema
            payload["response_format"] = fmt
        return payload

    async def _chunk_to_events(self, chunk: dict) -> AsyncIterator[StreamEvent]:
        """供应商 chunk → 标准事件流（usage / 思维链增量 / 内容增量 / 工具增量 / 结束）。

        顺序语义：同一 chunk 内思维链（reasoning_content）先于回答（content）产出，
        与推理模型"先想后答"的自然序一致；遇到即解析，无能力门控。
        """
        if chunk.get("usage"):
            yield UsageEvent(usage=_parse_usage(chunk["usage"]))
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("reasoning_content"):
                yield ReasoningDelta(text=delta["reasoning_content"])
            if delta.get("content"):
                yield ContentDelta(text=delta["content"])
            for tc in delta.get("tool_calls") or []:
                function = tc.get("function") or {}
                yield ToolCallDelta(
                    index=tc.get("index", 0),
                    id=tc.get("id"),
                    name=function.get("name"),
                    arguments_delta=function.get("arguments", ""),
                )
            if choice.get("finish_reason"):
                yield Done(finish_reason=_FINISH_MAP.get(choice["finish_reason"], "stop"))

    def _classify_http_error(self, status: int, body: str, headers: httpx.Headers) -> DomainError:
        """L2 错误分类：message 只含最小稳定信息（客户端），原始错误体进 detail（仅内部审计），防止供应商内部信息泄露给调用方。"""
        if status in (401, 403):
            code = ErrorCode.AUTH_FAILED
        elif status == 429:
            code = ErrorCode.RATE_LIMITED
        elif status >= 500:
            code = ErrorCode.PROVIDER_5XX
        else:
            code = ErrorCode.PROVIDER_ERROR
        retry_after_header = headers.get("Retry-After")
        return DomainError(
            code,
            _CLIENT_MESSAGES[code],
            layer=Layer.PROVIDER,
            retry_after=float(retry_after_header) if retry_after_header else None,
            detail={"status": status, "body": body},  # 原始信息仅内部审计
        )


def _parse_usage(usage: dict) -> Usage:
    """供应商 usage dict → 领域 Usage：提取缓存命中与推理思维链细目。"""
    return Usage(
        prompt_tokens=usage.get("prompt_tokens", 0),
        completion_tokens=usage.get("completion_tokens", 0),
        total_tokens=usage.get("total_tokens", 0),
        cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
        reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0),
    )


def _message_to_openai(msg: Message) -> dict:
    """领域消息 → OpenAI 消息 dict，跳过 None 字段。"""
    data: dict = {"role": msg.role.value}
    if isinstance(msg.content, list):
        parts: list[dict] = []
        for part in msg.content:
            if isinstance(part, TextContent):
                parts.append({"type": "text", "text": part.text})
            elif isinstance(part, ImageContent):
                parts.append({
                    "type": "image_url",
                    "image_url": {"url": part.image_url, "detail": part.detail},
                })
        data["content"] = parts
    elif msg.content is not None:
        data["content"] = msg.content
    if msg.tool_calls:
        data["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.arguments},
            }
            for tc in msg.tool_calls
        ]
    if msg.tool_call_id is not None:
        data["tool_call_id"] = msg.tool_call_id
    if msg.name is not None:
        data["name"] = msg.name
    return data
