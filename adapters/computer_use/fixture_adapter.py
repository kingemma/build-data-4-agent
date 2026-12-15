"""CUA 原始事件夹具：包含鼠标移动、点击、滚动、按键与失败/低置信样本。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

from core.adapter_sdk.base import SourceAdapter
from core.models import (
    ACL,
    EntityRef,
    HealthStatus,
    SourceProvenance,
    SourceType,
    UnifiedEvent,
)

TRACE_ID = "trace-m2-001"
SOURCE_ID = "opencua:agentnet:tool"
START = datetime(2026, 12, 2, 10, tzinfo=timezone.utc)

RAW_EVENTS: list[dict[str, Any]] = [
    {"event_type": "mouse_move", "x": 0.10, "y": 0.20, "frame_hash": "h1"},
    {"event_type": "mouse_move", "x": 0.15, "y": 0.25, "frame_hash": "h1"},
    {"event_type": "mouse_move", "x": 0.20, "y": 0.30, "frame_hash": "h1"},
    {"event_type": "click", "x": 0.20, "y": 0.30, "frame_hash": "h1"},
    {"event_type": "scroll", "delta": 2, "frame_hash": "h1"},
    {"event_type": "scroll", "delta": 3, "frame_hash": "h2"},
    {"event_type": "keydown", "key": "ctrl", "frame_hash": "h2"},
    {"event_type": "keyup", "key": "ctrl", "frame_hash": "h2"},
    {"event_type": "keydown", "key": "c", "frame_hash": "h2"},
    {"event_type": "keyup", "key": "c", "frame_hash": "h2"},
    {"event_type": "screenshot", "frame_hash": "h3"},
    {"event_type": "keydown", "key": "h", "frame_hash": "h3"},
    {"event_type": "keyup", "key": "h", "frame_hash": "h3"},
    {"event_type": "keydown", "key": "i", "frame_hash": "h3"},
    {"event_type": "keyup", "key": "i", "frame_hash": "h3"},
    {"event_type": "click", "x": 0.40, "y": 0.50, "frame_hash": "h3", "success": False},
    {"event_type": "click", "x": 0.60, "y": 0.70, "frame_hash": "h3", "confidence": 0.4},
]


class TrajectoryFixtureAdapter:
    source_id = SOURCE_ID
    source_type = SourceType.COMPUTER_USE

    def payloads(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for index, event in enumerate(RAW_EVENTS):
            payload = {
                "trace_id": TRACE_ID,
                "success": event.get("success", True),
                "confidence": event.get("confidence", 1.0),
                "human_verified": True,
                **event,
            }
            result[self._ref(index)] = payload
        return result

    async def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        for index, event in enumerate(RAW_EVENTS):
            moment = START + timedelta(seconds=index)
            yield UnifiedEvent(
                event_id=self._event_id(index),
                source_id=SOURCE_ID,
                source_type=self.source_type,
                event_time=moment,
                ingest_time=moment + timedelta(seconds=1),
                entity_ref=EntityRef(type="trajectory", id=TRACE_ID),
                payload_schema="urn:schema:cua_event:v1",
                payload_ref=self._ref(index),
                semantic_tags=["computer_use", TRACE_ID],
                provenance=SourceProvenance(
                    adapter="opencua",
                    connector_version="fixture-1.0",
                    upstream_cursor=moment.isoformat(),
                ),
                acl=ACL(tenant="acme", scopes=["cua:read"]),
            )

    def health_check(self) -> HealthStatus:
        return HealthStatus.OK

    @staticmethod
    def _ref(index: int) -> str:
        return f"s3://demo-bucket/cua/{TRACE_ID}/events/{index:04d}.json"

    @staticmethod
    def _event_id(index: int) -> str:
        """确定性事件 ID：重复引导同一夹具时幂等写入。"""
        return f"01JQ2{0:018d}{index:03d}"
