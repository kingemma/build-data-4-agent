"""§7.1 验收：10080 点压缩到 ≤400 tokens 且异常段不漏。"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from core.compression.timeseries import Point, TimeseriesCompressor
from core.contract_validation import validate

START = datetime(2026, 11, 25, tzinfo=timezone.utc)
HIGH_START, HIGH_END = 3000, 3010
LOW_START, LOW_END = 7000, 7005


def build_points() -> list[Point]:
    points: list[Point] = []
    for index in range(10080):
        value = 100 + 5 * math.sin(index / 1440 * 2 * math.pi)
        if HIGH_START <= index <= HIGH_END:
            value = 300 + (index - HIGH_START)
        if LOW_START <= index <= LOW_END:
            value = -150
        points.append(Point(START + timedelta(minutes=index), value))
    return points


def test_10080_points_fit_budget_and_keep_anomalies():
    segment = TimeseriesCompressor().compress(build_points(), intent="order_amount")

    validate(segment.model_dump(mode="json"), "compressed_segment.schema.json")
    assert len(build_points()) == 10080
    assert segment.token_estimate <= 400
    assert segment.sampling_strategy.name == "hierarchical_zscore_v1"
    assert segment.content["n"] == 10080
    assert segment.content["anomaly"]
    assert segment.content["raw"]

    covered = {
        minute
        for start, end, _ in segment.content["anomaly"]
        for minute in range(start, end + 1)
    }
    minute_indices = [
        int(point.timestamp.astimezone(timezone.utc).timestamp() // 60)
        for point in build_points()
    ]
    assert minute_indices[HIGH_START] in covered
    assert minute_indices[LOW_START] in covered


def test_stable_series_does_not_invent_anomalies():
    points = [
        Point(START + timedelta(minutes=index), 100 + math.sin(index / 60))
        for index in range(10080)
    ]
    segment = TimeseriesCompressor().compress(points)
    assert segment.token_estimate <= 400
    assert segment.content["anomaly"] == []
