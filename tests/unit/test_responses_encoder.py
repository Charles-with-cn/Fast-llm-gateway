"""Responses 出站编码器测试：帧序列快照、usage 缓存、Notice 注释、信息分级、结构一致。"""
from __future__ import annotations

import json

from fast_llm_gateway.api.normalizers import responses as norm
from fast_llm_gateway.domain.events import (
    ContentDelta,
    Done,
    ErrorEvent,
    MessageStart,
    Notice,
    ToolCallDelta,
    UsageEvent,
)
from fast_llm_gateway.domain.messages import Usage
from fast_llm_gateway.providers.base import collect


def _events(*events):  # type: ignore[no-untyped-def]
    """把事件元组包装为异步迭代器。"""
    async def _gen():  # type: ignore[no-untyped-def]
        for event in events:
            yield event
    return _gen()


def _frames(sse: list[str]) -> list[dict]:
    """解析 data 帧为 JSON 对象列表。"""
    return [json.loads(line.removeprefix("data: ")) for line in sse]


async def test_full_frame_sequence():
    """验证完整帧序列：开启三帧 → 增量 → 收尾四帧，text 聚合正确。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ContentDelta(text="hello"),
        ContentDelta(text=" world"),
        Done(finish_reason="stop"),
    ), response_id="resp-req1")]
    frames = _frames(sse)
    assert [f["type"] for f in frames] == [
        "response.created", "response.output_item.added", "response.content_part.added",
        "response.output_text.delta", "response.output_text.delta",
        "response.output_text.done", "response.content_part.done",
        "response.output_item.done", "response.completed",
    ]
    assert frames[3]["delta"] == "hello" and frames[4]["delta"] == " world"
    assert frames[5]["text"] == "hello world"
    completed = frames[8]["response"]
    assert completed["id"] == "resp-req1" and completed["status"] == "completed"
    assert completed["model"] == "fake-a/model-x"


async def test_usage_cached_into_completed():
    """验证 UsageEvent 不发帧、缓存并入 completed 且 cached/reasoning 细目完整。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ContentDelta(text="x"),
        UsageEvent(usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15,
                               cached_tokens=2, reasoning_tokens=1)),
        Done(finish_reason="stop"),
    ))]
    frames = _frames(sse)
    assert not any(f["type"] == "response.usage" for f in frames)  # usage 不单独发帧
    usage = frames[-1]["response"]["usage"]
    assert usage["input_tokens"] == 10 and usage["output_tokens"] == 5
    assert usage["total_tokens"] == 15
    assert usage["input_tokens_details"]["cached_tokens"] == 2
    assert usage["output_tokens_details"]["reasoning_tokens"] == 1


async def test_tool_call_delta_frame():
    """验证 ToolCallDelta 编码为 function_call_arguments.delta 且 item_id 关联。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ToolCallDelta(index=1, id="call_1", name="get_weather", arguments_delta='{"city"'),
        Done(finish_reason="tool_calls"),
    ))]
    frames = _frames(sse)
    delta = [f for f in frames if f["type"] == "response.function_call_arguments.delta"][0]
    assert delta["item_id"] == "call_1"
    assert delta["output_index"] == 1
    assert delta["delta"] == '{"city"'


async def test_notice_comment_line():
    """验证 Notice 编码为 SSE 注释行（SDK 无感）。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        Notice(reason="schema_repair", attempt=1),
        ContentDelta(text="{}"),
        Done(finish_reason="stop"),
    ))]
    comments = [line for line in sse if line.startswith(": ")]
    assert len(comments) == 1
    payload = json.loads(comments[0][2:])
    assert payload["reason"] == "schema_repair" and payload["attempt"] == 1


async def test_error_event_minimal_message():
    """验证 ErrorEvent 发 failed 帧后终止：message 最小文案，detail/内部信息不外发。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ErrorEvent(code="business_rule_violation", message="Output violates business rules",
                   layer="semantic"),
        ContentDelta(text="never"),  # 终止后不再有帧
    ))]
    frames = _frames(sse)
    assert frames[-1]["type"] == "response.failed"
    error = frames[-1]["response"]["error"]
    assert error == {"code": "business_rule_violation", "message": "Output violates business rules"}
    assert frames[-1]["response"]["status"] == "failed"


async def test_from_domain_matches_completed_structure():
    """验证 from_domain 对象与流式 completed 帧内 response 结构一致。"""
    events = (
        MessageStart(resolved_model="fake-a/model-x"),
        ContentDelta(text="hello world"),
        UsageEvent(usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)),
        Done(finish_reason="stop"),
    )
    sse = [f async for f in norm.to_sse(_events(*events), response_id="resp-req1")]
    completed = _frames(sse)[-1]["response"]
    result = await collect(_events(*events))
    obj = norm.from_domain(result, "resp-req1")
    for key in ("id", "object", "status", "model", "output", "usage"):
        assert obj[key] == completed[key], f"字段 {key} 不一致"
