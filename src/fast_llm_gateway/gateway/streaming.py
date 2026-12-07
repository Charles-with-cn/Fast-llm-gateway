"""流式闸门与终态机：fallback 边界、TTFT 打点、唯一终态、取消传播。"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import AsyncIterator, Callable

from ..domain.errors import DomainError, ErrorCode, Layer
from ..domain.events import (
    ContentDelta,
    Done,
    ErrorEvent,
    ReasoningDelta,
    StreamEvent,
    TerminalState,
    ToolCallDelta,
    UsageEvent,
)


@dataclass
class StreamTerminal:
    """终态记录：单点迁移，guard 保证 completed/failed/cancelled 只写入一次。

    并发发生"调用方断开、模型完成、超时"时，先迁移者生效，后到者被拒绝。
    """

    state: TerminalState | None = None   # 当前终态，None 表示流仍在进行
    reason: str = ""                     # 终态原因（错误码或断开说明），供审计记录

    def transition(self, target: TerminalState, reason: str = "") -> bool:
        """原子迁移到目标终态：已存在终态则拒绝并返回 False。"""
        if self.state is not None:
            return False
        self.state = target
        self.reason = reason
        return True


async def gate_stream(
    stream: AsyncIterator[StreamEvent],
    ttft_timeout: float,
    terminal: StreamTerminal,
    on_ttft: Callable[[float], None] | None = None,
) -> AsyncIterator[StreamEvent]:
    """包装 Adapter 事件流，实现四条硬性规则。

    - 首个内容事件之前：DomainError 原样上抛（engine 可重试/fallback），不迁移终态
    - 首个内容事件之后：异常翻译为 ErrorEvent 终止流，终态 FAILED（禁止换模型拼接续写）
    - 调用方断开（GeneratorExit/CancelledError）：终态 CANCELLED，关闭上游流同步取消调用
    - 收到 Done 方记 COMPLETED；无 Done 耗尽按断流处理（已流出 → error 帧 + FAILED；未流出 → UPSTREAM_TRUNCATED 上抛交重试/fallback）
    - 首内容事件回调 on_ttft，超 ttft_timeout 抛 TIMEOUT
    """
    started = time.monotonic()
    first_chunk_sent = False   # 首 chunk 闸门标志：决定是否还允许 fallback
    ttft_recorded = False
    saw_done = False           # 终结事件标志：无 Done 耗尽 = 断流
    try:
        async for event in stream:
            # 首个内容/思维链事件到达：打点 TTFT（思考=存活信号），超预算则在输出前抛超时
            if not ttft_recorded and isinstance(event, (ContentDelta, ToolCallDelta, ReasoningDelta)):
                ttft_ms = (time.monotonic() - started) * 1000
                if ttft_ms > ttft_timeout * 1000 and not first_chunk_sent:
                    raise DomainError(
                        ErrorCode.TIMEOUT,
                        f"TTFT exceeded {ttft_timeout}s budget.",
                        layer=Layer.PROVIDER,
                    )
                ttft_recorded = True
                if on_ttft:
                    on_ttft(ttft_ms)
            # 思维链流出同样锁端点：禁止换模型拼接两家的思维链与回答
            if isinstance(event, (ContentDelta, ToolCallDelta, ReasoningDelta, UsageEvent, Done)):
                first_chunk_sent = True
            if isinstance(event, Done):
                saw_done = True
            yield event
        if saw_done:
            terminal.transition(TerminalState.COMPLETED)
        elif first_chunk_sent:
            # 断流且内容已流出：不重试不拼接，error 帧 + FAILED
            if terminal.transition(TerminalState.FAILED, ErrorCode.UPSTREAM_TRUNCATED.value):
                yield ErrorEvent(
                    code=ErrorCode.UPSTREAM_TRUNCATED.value,
                    message="Upstream stream ended without a terminal event.",
                    layer=Layer.TRANSPORT.value,
                )
        else:
            # 断流且未流出：上抛交 engine 重试/fallback（UPSTREAM_TRUNCATED ∈ RETRYABLE）
            raise DomainError(
                ErrorCode.UPSTREAM_TRUNCATED,
                "Upstream stream ended without a terminal event.",
                layer=Layer.TRANSPORT,
            )
    except (asyncio.CancelledError, GeneratorExit):
        # 调用方断开：记 CANCELLED 并主动关闭上游流（停止生成与计费），然后继续传播取消
        terminal.transition(TerminalState.CANCELLED, "caller disconnected")
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            await aclose()
        raise
    except DomainError as err:
        if first_chunk_sent:
            # 流已开始对外输出：降级为 error 事件终止，不重试不 fallback
            if terminal.transition(TerminalState.FAILED, err.code.value):
                yield ErrorEvent(code=err.code.value, message=err.message, layer=err.layer.value)
            return
        raise  # 首 chunk 前：上抛给 engine 决策重试/fallback，不占用终态
    except Exception as exc:
        # 防御层：不变量（Adapter 出口只允许 StreamEvent/DomainError）失效时兜底归一化，按 DomainError 分支语义处理
        if first_chunk_sent:
            # 流已开始对外输出：降级为 error 事件终止，终态 FAILED
            if terminal.transition(TerminalState.FAILED, ErrorCode.INTERNAL.value):
                yield ErrorEvent(
                    code=ErrorCode.INTERNAL.value,
                    message="internal stream error",
                    layer=Layer.PROVIDER.value,
                )
            return
        # 首 chunk 前：包装为 DomainError 上抛，交引擎重试/fallback
        raise DomainError(
            ErrorCode.INTERNAL,
            f"unexpected stream error: {exc}",
            layer=Layer.PROVIDER,
        ) from exc
