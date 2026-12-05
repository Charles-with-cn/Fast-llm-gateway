"""Fake Adapter：可编程测试替身，按脚本返回事件序列或注入错误。"""
from __future__ import annotations

from typing import AsyncIterator

from fast_llm_gateway.domain.events import (
    ContentDelta,
    Done,
    MessageStart,
    StreamEvent,
    UsageEvent,
)
from fast_llm_gateway.domain.messages import Usage


class FakeAdapter:
    """实现 ModelAdapter 协议的测试替身。

    script：按序消费的行为脚本——每项是一次调用的行为：
    Exception 实例表示该次调用直接抛出；list 表示该次调用按序产出
    （列表内元素为 StreamEvent 原样产出，Exception 实例表示中途抛出）。
    调用次数超过脚本长度时重复最后一个行为。
    calls：记录每次调用的请求，供断言真实调用次数。
    """

    def __init__(self, name: str, capabilities, script: list) -> None:  # type: ignore[no-untyped-def]
        """以端点 id、能力矩阵与行为脚本初始化。"""
        self.name = name
        self.capabilities = capabilities
        self._script = list(script)
        self.calls: list = []

    async def chat_stream(self, req) -> AsyncIterator[StreamEvent]:  # type: ignore[no-untyped-def]
        """按脚本产出事件或抛出错误，并记录调用请求。"""
        self.calls.append(req)
        behavior = self._script[min(len(self.calls) - 1, len(self._script) - 1)]
        if isinstance(behavior, Exception):
            raise behavior
        for item in behavior:
            if isinstance(item, Exception):
                raise item  # 脚本内的异常表示流中途失败
            yield item

    async def responses_stream(self, req) -> AsyncIterator[StreamEvent]:  # type: ignore[no-untyped-def]
        """Responses 形态：同构委托 chat_stream。"""
        async for event in self.chat_stream(req):
            yield event


def ok_events(text: str = "hi", resolved_model: str = "fake-a/model-x") -> list:
    """构造一段正常完成的事件序列（MessageStart → ContentDelta → Usage → Done）。"""
    return [
        MessageStart(resolved_model=resolved_model),
        ContentDelta(text=text),
        UsageEvent(usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)),
        Done(finish_reason="stop"),
    ]
