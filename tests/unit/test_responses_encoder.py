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
    ReasoningDelta,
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


async def test_reasoning_full_frame_sequence():
    """221 验证思维链流全序列：reasoning 独立输出项先想后答，completed.output=[reasoning, message]。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ReasoningDelta(text="think "),
        ReasoningDelta(text="step"),
        ContentDelta(text="answer"),
        Done(finish_reason="stop"),
    ), response_id="resp-r1")]
    frames = _frames(sse)
    assert [f["type"] for f in frames] == [
        "response.created",
        "response.output_item.added", "response.reasoning_summary_part.added",
        "response.reasoning_summary_text.delta", "response.reasoning_summary_text.delta",
        "response.reasoning_summary_part.done", "response.output_item.done",
        "response.output_item.added", "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.done", "response.content_part.done",
        "response.output_item.done", "response.completed",
    ]
    reasoning_added = frames[1]
    assert reasoning_added["output_index"] == 0
    assert reasoning_added["item"]["id"] == "resp-r1-rs"
    assert reasoning_added["item"]["type"] == "reasoning"
    assert frames[3]["delta"] == "think " and frames[4]["delta"] == "step"
    assert frames[5]["part"]["text"] == "think step"          # part.done 聚合全文
    reasoning_done = frames[6]["item"]
    assert reasoning_done["status"] == "completed"
    assert reasoning_done["summary"] == [{"type": "summary_text", "text": "think step"}]
    message_added = frames[7]
    assert message_added["output_index"] == 1                  # message 懒开启领 index=1
    assert message_added["item"]["id"] == "resp-r1-msg"
    assert frames[8]["output_index"] == 1
    assert frames[9]["delta"] == "answer" and frames[9]["output_index"] == 1
    completed = frames[13]["response"]
    assert [item["type"] for item in completed["output"]] == ["reasoning", "message"]
    assert completed["output"][0]["summary"][0]["text"] == "think step"
    assert completed["output"][1]["content"][0]["text"] == "answer"


async def test_no_reasoning_regression():
    """222 验证无思维链回归：message item index=0，帧序列与修复前一致（仅开启帧推迟到首个 ContentDelta）。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ContentDelta(text="hello"),
        ContentDelta(text=" world"),
        Done(finish_reason="stop"),
    ), response_id="resp-r2")]
    frames = _frames(sse)
    assert [f["type"] for f in frames] == [
        "response.created", "response.output_item.added", "response.content_part.added",
        "response.output_text.delta", "response.output_text.delta",
        "response.output_text.done", "response.content_part.done",
        "response.output_item.done", "response.completed",
    ]
    message_frames = [f for f in frames if f.get("item_id") == "resp-r2-msg" or f["type"] in (
        "response.output_item.added", "response.output_item.done")]
    assert all(f.get("output_index") == 0 for f in message_frames)  # message item 恒为 index=0
    assert frames[3]["delta"] == "hello" and frames[4]["delta"] == " world"
    completed = frames[-1]["response"]
    assert len(completed["output"]) == 1                          # 无思维链：仅 message 项
    assert completed["output"][0]["type"] == "message"


async def test_reasoning_only_no_content():
    """223 验证仅思维链无正文：reasoning 正常收尾 + 空 message item 开闭 + completed 形状完整。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ReasoningDelta(text="why "),
        ReasoningDelta(text="not"),
        Done(finish_reason="stop"),
    ), response_id="resp-r3")]
    frames = _frames(sse)
    types = [f["type"] for f in frames]
    assert types == [
        "response.created",
        "response.output_item.added", "response.reasoning_summary_part.added",
        "response.reasoning_summary_text.delta", "response.reasoning_summary_text.delta",
        "response.reasoning_summary_part.done", "response.output_item.done",
        "response.output_item.added", "response.content_part.added",
        "response.output_text.done", "response.content_part.done",
        "response.output_item.done", "response.completed",
    ]
    assert frames[6]["item"]["summary"][0]["text"] == "why not"     # Done 处 reasoning 收尾
    empty_message = frames[11]["item"]                              # 空 message item 闭合
    assert empty_message["type"] == "message" and empty_message["status"] == "completed"
    assert empty_message["content"] == [{"type": "output_text", "text": "", "annotations": []}]
    completed = frames[-1]["response"]
    assert [item["type"] for item in completed["output"]] == ["reasoning", "message"]
    assert completed["status"] == "completed"


async def test_interleaved_content_before_reasoning():
    """224 验证交错免疫：ContentDelta 先于 ReasoningDelta → message 开 index=0，reasoning 懒开启 index=1，帧均合法。"""
    sse = [f async for f in norm.to_sse(_events(
        MessageStart(resolved_model="fake-a/model-x"),
        ContentDelta(text="a"),
        ReasoningDelta(text="why"),
        ContentDelta(text="b"),
        Done(finish_reason="stop"),
    ), response_id="resp-r4")]
    frames = _frames(sse)
    types = [f["type"] for f in frames]
    message_added = frames[types.index("response.output_item.added")]
    assert message_added["output_index"] == 0                       # message 先开领 index=0
    assert message_added["item"]["id"] == "resp-r4-msg"
    reasoning_open_idx = types.index("response.reasoning_summary_part.added")
    reasoning_added = frames[reasoning_open_idx - 1]
    assert reasoning_added["type"] == "response.output_item.added"
    assert reasoning_added["output_index"] == 1                     # reasoning 懒开启领 index=1
    assert reasoning_added["item"]["id"] == "resp-r4-rs"
    text_deltas = [f for f in frames if f["type"] == "response.output_text.delta"]
    assert [f["delta"] for f in text_deltas] == ["a", "b"]
    assert all(f["output_index"] == 0 for f in text_deltas)         # message 帧统一 index=0
    reasoning_deltas = [f for f in frames if f["type"] == "response.reasoning_summary_text.delta"]
    assert all(f["output_index"] == 1 for f in reasoning_deltas)    # reasoning 帧统一 index=1
    completed = frames[-1]["response"]
    assert [item["type"] for item in completed["output"]] == ["reasoning", "message"]
