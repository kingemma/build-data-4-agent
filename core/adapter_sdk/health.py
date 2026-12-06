"""适配器健康状态注册表。降级返回必须基于真实状态，而非硬编码 ok。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from core.models import HealthStatus


@dataclass(frozen=True)
class HealthSnapshot:
    source_id: str
    status: HealthStatus
    reason: str
    updated_at: str


class AdapterHealthRegistry:
    def __init__(self) -> None:
        self._snapshots: dict[str, HealthSnapshot] = {}

    def mark(self, source_id: str, status: HealthStatus, reason: str = "") -> None:
        self._snapshots[source_id] = HealthSnapshot(
            source_id=source_id,
            status=status,
            reason=reason[:512],
            updated_at=datetime.now(timezone.utc).isoformat(),
        )

    def status(self, source_id: str) -> HealthStatus:
        snapshot = self._snapshots.get(source_id)
        return snapshot.status if snapshot else HealthStatus.DOWN

    def snapshot(self, source_id: str) -> dict[str, str] | None:
        snapshot = self._snapshots.get(source_id)
        if snapshot is None:
            return None
        return {
            "id": snapshot.source_id,
            "health": snapshot.status.value,
            "reason": snapshot.reason,
            "updated_at": snapshot.updated_at,
        }

    def degraded_sources(self) -> list[str]:
        return sorted(
            source_id
            for source_id, snapshot in self._snapshots.items()
            if snapshot.status != HealthStatus.OK
        )
