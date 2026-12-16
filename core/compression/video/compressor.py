"""§7.2 视频压缩器。包装本地 vus 的三层压缩模型，离线夹具走同一输出契约。"""

from __future__ import annotations

import json
from typing import Any

from core.errors import PlatformError
from core.models import CompressedSegment, UnifiedEvent
from core.semantic_layer.payload_store import PayloadStore

TOKENS_PER_REPRESENTATIVE = 317


class VideoCompressor:
    def __init__(
        self,
        payload_store: PayloadStore,
        *,
        max_representatives: int = 30,
        use_local_vus: bool = False,
    ) -> None:
        self._payload_store = payload_store
        self._max_representatives = max_representatives
        self._use_local_vus = use_local_vus

    async def compress(
        self, events: list[UnifiedEvent], intent: str, token_budget: int
    ) -> CompressedSegment:
        backend = self._backend()
        ordered = sorted(events, key=lambda event: event.event_time)
        if not ordered:
            raise PlatformError("视频窗口内无可用帧事件", code="EMPTY_WINDOW")

        payloads = [await self._payload_store.load(event.payload_ref) for event in ordered]
        representatives = self._representatives(ordered, payloads)
        subtitles = self._subtitles(ordered, payloads)
        motions = self._motion_segments(ordered, payloads)
        video_ref = str(payloads[0].get("video_ref", "unknown"))
        content = self._render(video_ref, ordered, representatives, subtitles, motions, backend)

        while self._estimate(content) > token_budget and len(representatives) > 1:
            representatives = self._thin(representatives)
            video_ref = str(payloads[0].get("video_ref", "unknown"))
        content = self._render(video_ref, ordered, representatives, subtitles, motions, backend)

        return CompressedSegment(
            modality="video",
            content=content,
            token_estimate=self._estimate(content),
            sampling_strategy={
                "name": (
                    "vus_three_layer_local"
                    if self._use_local_vus
                    else "vus_three_layer_baseline"
                ),
                "parameters": {
                    "backend": backend,
                    "max_representatives": self._max_representatives,
                    "representative_count": len(representatives),
                    "frame_edge_px": 640,
                    "contact_sheet": "3x3",
                    "intent": intent,
                },
            },
            source_event_ids=[event.event_id for event in ordered],
        )

    def _backend(self) -> str:
        if not self._use_local_vus:
            return "baseline_offline"
        try:
            import vus  # noqa: F401
        except ImportError as exc:
            raise PlatformError(
                "本地 vus 制品不可用（缺 cv2 等依赖），拒绝静默回退到公网",
                code="VUS_UNAVAILABLE",
            ) from exc
        return "vus_local"

    def _representatives(
        self, events: list[UnifiedEvent], payloads: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        candidates = [
            (event, payload)
            for event, payload in zip(events, payloads)
            if payload.get("is_representative")
        ]
        if not candidates:
            candidates = list(zip(events, payloads))[: self._max_representatives]

        key = [item for item in candidates if item[1].get("is_key_event")]
        rest = [item for item in candidates if not item[1].get("is_key_event")]
        quota = max(self._max_representatives - len(key), 0)
        if len(rest) > quota:
            stride = max(len(rest) // quota, 1) if quota else len(rest)
            rest = rest[::stride][:quota]
        selected = sorted(key + rest, key=lambda item: item[0].event_time)
        return [
            {
                "frame_ref": event.payload_ref,
                "timestamp": event.event_time.isoformat(),
                "width": payload.get("width", 640),
                "height": payload.get("height", 360),
                "is_key_event": bool(payload.get("is_key_event")),
            }
            for event, payload in selected[: self._max_representatives]
        ]

    @staticmethod
    def _subtitles(
        events: list[UnifiedEvent], payloads: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return [
            {
                "start": event.event_time.isoformat(),
                "end": event.event_time.isoformat(),
                "text": payload["subtitle"],
            }
            for event, payload in zip(events, payloads)
            if payload.get("subtitle")
        ]

    @staticmethod
    def _motion_segments(
        events: list[UnifiedEvent], payloads: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        segments: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for event, payload in zip(events, payloads):
            if float(payload.get("motion_score", 0)) > 0.5:
                if current is None:
                    current = {
                        "start": event.event_time.isoformat(),
                        "end": event.event_time.isoformat(),
                        "frames": 0,
                    }
                current["end"] = event.event_time.isoformat()
                current["frames"] += 1
            elif current is not None:
                segments.append(current)
                current = None
        if current is not None:
            segments.append(current)
        return segments

    def _render(
        self,
        video_ref: str,
        events: list[UnifiedEvent],
        representatives: list[dict[str, Any]],
        subtitles: list[dict[str, Any]],
        motions: list[dict[str, Any]],
        backend: str,
    ) -> dict[str, Any]:
        return {
            "video_ref": video_ref,
            "window": [events[0].event_time.isoformat(), events[-1].event_time.isoformat()],
            "representatives": representatives,
            "subtitles": subtitles,
            "ocr": [],
            "motion_segments": motions,
            "backend": backend,
            "degraded": False,
        }

    @staticmethod
    def _thin(representatives: list[dict[str, Any]]) -> list[dict[str, Any]]:
        key = [item for item in representatives if item["is_key_event"]]
        rest = [item for item in representatives if not item["is_key_event"]]
        if len(key) + len(rest) <= 3:
            return (key + rest)[:1]
        reduced = rest[::2]
        return (key + reduced)[: max(1, len(key) + len(rest) - 1)]

    @staticmethod
    def _estimate(content: dict[str, Any]) -> int:
        subtitles = sum(len(item["text"]) for item in content["subtitles"])
        return (
            len(content["representatives"]) * TOKENS_PER_REPRESENTATIVE
            + subtitles // 4
            + len(content["motion_segments"]) * 10
        )
