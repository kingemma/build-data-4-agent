"""§7.4 统一压缩接口。三个实现都输出 CompressedSegment。"""

from __future__ import annotations

from typing import Protocol

from core.models import CompressedSegment, UnifiedEvent


class Compressor(Protocol):
    async def compress(
        self,
        events: list[UnifiedEvent],
        intent: str,
        token_budget: int,
    ) -> CompressedSegment: ...
