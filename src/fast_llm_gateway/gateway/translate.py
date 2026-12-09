"""双协议请求互译：客户端形态与上游协议解耦的桥接层。

仅在端点原生不支持客户端契约时启用（原生优先，桥接兜底）；
翻译是协议适配而非能力模拟——真能力缺口（tools 等）仍在漏斗层明确拒绝。
"""
from __future__ import annotations

from ..domain.messages import ChatRequest, Message, ResponsesRequest, Role


def chat_to_responses(req: ChatRequest) -> ResponsesRequest:
    """Chat 领域请求 → Responses 领域请求（端点仅原生支持 responses 时的桥接）。

    messages 直接作为 input（Responses 的 input 接受含 system 角色的消息列表，
    不强行拆到 instructions，避免语义重排）；stop/seed/parallel_tool_calls
    无 Responses 对应物，静默丢弃（尽力而为参数，非能力承诺）；
    结构化格式领域同源（ResponseFormat）直接透传为 text_format。
    """
    return ResponsesRequest(
        request_id=req.request_id,
        requested_model=req.requested_model,
        input=list(req.messages),
        instructions=None,
        stream=req.stream,
        max_output_tokens=req.max_output_tokens,
        temperature=req.temperature,
        top_p=req.top_p,
        tools=req.tools,
        tool_choice=req.tool_choice,
        text_format=req.response_format,
    )


def responses_to_chat(req: ResponsesRequest) -> ChatRequest:
    """Responses 领域请求 → Chat 领域请求（端点仅原生支持 chat 时的桥接）。

    instructions 翻译为前置 system message（官方语义等价物）；
    input 为纯文本时包装为单条 user message；
    结构化格式领域同源（ResponseFormat）直接透传为 response_format。
    """
    if isinstance(req.input, str):
        messages = [Message(role=Role.USER, content=req.input)]
    else:
        messages = list(req.input)
    if req.instructions:
        messages.insert(0, Message(role=Role.SYSTEM, content=req.instructions))
    return ChatRequest(
        request_id=req.request_id,
        requested_model=req.requested_model,
        messages=messages,
        stream=req.stream,
        max_output_tokens=req.max_output_tokens,
        temperature=req.temperature,
        top_p=req.top_p,
        tools=req.tools,
        tool_choice=req.tool_choice,
        response_format=req.text_format,
    )
