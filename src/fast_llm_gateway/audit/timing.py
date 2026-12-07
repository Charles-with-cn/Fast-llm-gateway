"""六层延迟打点器：总延迟不只记一个数字，分层分解定位优化方向。"""
from __future__ import annotations

import time


class CallTimer:
    """六层延迟打点器：entry → route → render → headers → first_token → done。"""

    def __init__(self) -> None:
        """初始化并记录 entry（进入网关）时刻。"""
        self._marks: dict[str, float] = {"entry": time.monotonic()}

    def mark(self, point: str) -> None:
        """记录打点时刻，重复打点保留首次，保证 TTFT 口径不被覆盖。"""
        if point not in self._marks:
            self._marks[point] = time.monotonic()

    def breakdown(self) -> dict[str, int]:
        """输出六层延迟分解（毫秒），缺失打点的层记 0。

        打点缺失说明：done 缺失 = 请求在完成前失败（breakdown 前由调用方兜底打点，
        total_ms 始终真实）；中间层（headers/first_token）缺失 = 未进入流式阶段，
        对应层记 0 为口径内行为。
        """
        m = self._marks
        return {
            "gateway_queue_ms": _span(m, "entry", "route_start"),
            "prompt_render_ms": _span(m, "render_start", "render_end"),
            "route_ms": _span(m, "route_start", "route_end"),
            "provider_connect_ms": _span(m, "route_end", "headers"),
            "time_to_first_token_ms": _span(m, "headers", "first_token"),
            "generation_ms": _span(m, "first_token", "done"),
            "total_ms": _span(m, "entry", "done"),
        }


def _span(marks: dict[str, float], start: str, end: str) -> int:
    """计算两个打点之间的毫秒数，任一缺失返回 0。"""
    if start in marks and end in marks:
        return int((marks[end] - marks[start]) * 1000)
    return 0
