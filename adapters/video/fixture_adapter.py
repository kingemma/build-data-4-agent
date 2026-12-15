"""30 分钟视频帧夹具。确定性生成，不依赖真实视频文件与模型权重。"""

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

VIDEO_REF = "camera-1"
SOURCE_ID = "videopipe:rtsp:camera-1"
START = datetime(2026, 12, 2, tzinfo=timezone.utc)
FRAME_COUNT = 60


class VideoFixtureAdapter:
    source_id = SOURCE_ID
    source_type = SourceType.VIDEO

    def payloads(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for index in range(FRAME_COUNT):
            is_representative = index % 2 == 0 or index in {7, 23}
            is_key_event = index in {7, 23}
            result[self._ref(index)] = {
                "video_ref": VIDEO_REF,
                "frame_index": index,
                "width": 640,
                "height": 360,
                "is_representative": is_representative,
                "is_key_event": is_key_event,
                "subtitle": f"第 {index + 1} 段字幕" if is_representative else "",
                "ocr": "",
                "motion_score": 0.8 if index in {7, 23, 24} else 0.1,
            }
        return result

    async def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        for index in range(FRAME_COUNT):
            moment = START + timedelta(seconds=index * 30)
            ref = self._ref(index)
            yield UnifiedEvent(
                event_id=self._event_id(index),
                source_id=SOURCE_ID,
                source_type=self.source_type,
                event_time=moment,
                ingest_time=moment + timedelta(seconds=2),
                entity_ref=EntityRef(type="video", id=VIDEO_REF),
                payload_schema="urn:schema:video_frame:v1",
                payload_ref=ref,
                semantic_tags=["video", VIDEO_REF],
                provenance=SourceProvenance(
                    adapter="videopipe+vus",
                    connector_version="fixture-1.0",
                    upstream_cursor=moment.isoformat(),
                ),
                acl=ACL(tenant="acme", scopes=["video:read"]),
            )

    def health_check(self) -> HealthStatus:
        return HealthStatus.OK

    @staticmethod
    def _ref(index: int) -> str:
        return f"s3://demo-bucket/video/{VIDEO_REF}/frames/{index:04d}.jpg"

    @staticmethod
    def _event_id(index: int) -> str:
        """确定性事件 ID：重复引导同一夹具时幂等写入。"""
        return f"01JQ1{0:018d}{index:03d}"
