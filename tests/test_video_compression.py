"""§7.2 验收：30 分钟视频 ≤30 代表帧 + 对齐字幕，token 可预估。"""

from __future__ import annotations

import sys

import pytest

from adapters.video.fixture_adapter import FRAME_COUNT, VideoFixtureAdapter
from core.compression.video import VideoCompressor
from core.contract_validation import validate
from core.errors import PlatformError
from core.semantic_layer import InMemoryPayloadStore


async def test_video_fixture_covers_30_minutes():
    events = [event async for event in VideoFixtureAdapter().fetch()]
    span = (events[-1].event_time - events[0].event_time).total_seconds()
    assert len(events) == FRAME_COUNT == 60
    assert span == 1770
    assert VideoFixtureAdapter().health_check().value == "ok"


async def test_30_minutes_compresses_to_30_representatives(gateway):
    segment = await gateway.service.describe_video("camera-1", "token-all-scopes")

    validate(segment, "compressed_segment.schema.json")
    assert segment["modality"] == "video"
    assert len(segment["content"]["representatives"]) <= 30
    assert sum(1 for item in segment["content"]["representatives"] if item["is_key_event"]) == 2
    assert segment["content"]["subtitles"]
    assert segment["token_estimate"] > 0
    assert segment["sampling_strategy"]["parameters"]["frame_edge_px"] == 640
    assert segment["content"]["degraded"] is False


async def test_time_range_filters_frames(gateway):
    segment = await gateway.service.describe_video(
        "camera-1",
        "token-all-scopes",
        time_range={"start": "2026-12-02T00:10:00Z", "end": "2026-12-02T00:15:00Z"},
    )
    assert segment["content"]["window"][0] >= "2026-12-02T00:10:00+00:00"


async def test_local_vus_fails_closed_when_backend_unavailable(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setitem(sys.modules, "vus", None)
    compressor = VideoCompressor(InMemoryPayloadStore(), use_local_vus=True)
    with pytest.raises(PlatformError, match="vus"):
        await compressor.compress([], "", 4000)
