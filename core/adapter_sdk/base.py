"""适配器统一协议。五个源各自实现，禁止在适配器里写语义/压缩/权限逻辑。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from core.models import HealthStatus, SourceType, UnifiedEvent


class SourceAdapter(Protocol):
    source_id: str
    source_type: SourceType

    def fetch(self, cursor: str | None) -> AsyncIterator[UnifiedEvent]:
        """从上游拉取增量事件，映射为 UnifiedEvent 后交给下游。"""
        ...

    def health_check(self) -> HealthStatus:
        """上游连通性检查。"""
        ...
