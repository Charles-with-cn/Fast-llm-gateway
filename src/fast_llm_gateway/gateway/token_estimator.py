"""Token 估算：一套组件两处复用（路由 context_window 过滤 + Bundle context 预算）。

定位是"守门"而非"计费"：估算值 × 1.1 安全系数，宁可误拒不可漏放；
计费永远以上游返回的 usage 为准。
"""
from __future__ import annotations

from ..domain.messages import Message

_SAFETY_FACTOR = 1.1   # 安全系数：对冲启发式估算误差


def estimate_messages_tokens(messages: list[Message]) -> int:
    """估算消息列表的 token 数：OpenAI 系用 tiktoken（接近精确），缺失时降级启发式（字符数÷4）。"""
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("cl100k_base")
        return sum(len(encoding.encode(_message_text(m))) + 4 for m in messages)  # 每消息 4 token 结构开销
    except ImportError:
        return sum(len(_message_text(m)) // 4 + 4 for m in messages)


def fits_budget(messages: list[Message], max_output_tokens: int | None, budget_tokens: int) -> bool:
    """守门检查：(输入估算 + 输出预留) × 1.1 是否不超预算。"""
    estimated = estimate_messages_tokens(messages) + (max_output_tokens or 0)
    return estimated * _SAFETY_FACTOR <= budget_tokens


def _message_text(message: Message) -> str:
    """提取消息纯文本用于估算：多模态内容块按文本部分累加。"""
    if isinstance(message.content, str):
        return message.content
    if isinstance(message.content, list):
        return "".join(getattr(part, "text", "image") for part in message.content)
    return ""
