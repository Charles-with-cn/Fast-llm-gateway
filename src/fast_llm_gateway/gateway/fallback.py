"""fallback 链：按路由决策的评分顺序遍历有效端点。"""
from __future__ import annotations

from dataclasses import dataclass, field

from .router import RouteDecision


@dataclass
class FallbackChain:
    """fallback 链游标：沿决策的有效端点顺序逐次推进。"""

    decision: RouteDecision
    _index: int = 0
    walked: list[str] = field(default_factory=list)  # 已走过的端点，写入 fallback 轨迹

    def next(self) -> str | None:
        """链顺序 = 评分降序，首元素即 winner；耗尽后上层抛 all_providers_exhausted。"""
        if self._index >= len(self.decision.ordered):
            return None
        endpoint_id = self.decision.ordered[self._index]
        self._index += 1
        self.walked.append(endpoint_id)
        return endpoint_id
