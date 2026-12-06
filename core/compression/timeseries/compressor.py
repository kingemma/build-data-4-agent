"""§7.1 时序压缩器。原始点 → 分钟桶 → 小时桶，异常段附近保留原始精度。

不依赖 numpy / scipy：z-score 与斜率用标准库计算，避免生产环境额外重量级依赖。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import fmean, pstdev

from core.models import CompressedSegment


@dataclass(frozen=True)
class Point:
    timestamp: datetime
    value: float


@dataclass
class _Bucket:
    index: int
    values: list[float]

    @property
    def minimum(self) -> float:
        return min(self.values)

    @property
    def maximum(self) -> float:
        return max(self.values)

    @property
    def mean(self) -> float:
        return fmean(self.values)

    @property
    def slope(self) -> float:
        if len(self.values) < 2:
            return 0.0
        return (self.values[-1] - self.values[0]) / (len(self.values) - 1)

    def compact(self) -> list[float]:
        return [
            self.index,
            round(self.minimum, 1),
            round(self.maximum, 1),
            round(self.mean, 1),
            round(self.slope, 2),
        ]


class TimeseriesCompressor:
    def __init__(
        self,
        *,
        z_threshold: float = 3.0,
        token_budget: int = 400,
        token_divisor: int = 4,
    ) -> None:
        self._z_threshold = z_threshold
        self._token_budget = token_budget
        self._token_divisor = token_divisor

    def compress(
        self,
        points: list[Point],
        *,
        intent: str = "",
        source_event_ids: list[str] | None = None,
    ) -> CompressedSegment:
        ordered = sorted(points, key=lambda point: point.timestamp)
        if not ordered:
            raise ValueError("时序输入不能为空")

        minute_buckets = self._bucketize(ordered, bucket_minutes=1)
        hour_buckets = self._bucketize(ordered, bucket_minutes=60)
        day_buckets = self._bucketize(ordered, bucket_minutes=1440)

        change_points = self._change_points(hour_buckets)
        anomaly_indices = self._anomaly_minutes(minute_buckets, hour_buckets)
        segments = self._segments(anomaly_indices)
        detail_hours = self._detail_hours(hour_buckets, segments, change_points)
        raw_points = self._raw_points(minute_buckets, segments)

        content = self._render(
            ordered, day_buckets, hour_buckets, detail_hours, change_points, segments, raw_points
        )
        content = self._fit_budget(
            content, day_buckets, hour_buckets, detail_hours, change_points, segments, raw_points
        )

        return CompressedSegment(
            modality="timeseries",
            content=content,
            token_estimate=self._estimate(content),
            sampling_strategy={
                "name": "hierarchical_zscore_v1",
                "parameters": {
                    "intent": intent,
                    "z_threshold": self._z_threshold,
                    "layers": ["minute", "hour", "day"],
                    "raw_detail": "anomaly_segments_only",
                },
            },
            source_event_ids=source_event_ids or [],
        )

    def _bucketize(self, points: list[Point], *, bucket_minutes: int) -> list[_Bucket]:
        grouped: dict[int, list[float]] = {}
        for point in points:
            moment = point.timestamp.astimezone(timezone.utc)
            index = int(moment.timestamp()) // (bucket_minutes * 60)
            grouped.setdefault(index, []).append(point.value)
        return [_Bucket(index=index, values=values) for index, values in sorted(grouped.items())]

    def _change_points(self, hours: list[_Bucket]) -> list[int]:
        if len(hours) < 3:
            return []
        means = [bucket.mean for bucket in hours]
        diffs = [means[index] - means[index - 1] for index in range(1, len(means))]
        average = fmean(diffs)
        deviation = pstdev(diffs)
        if deviation == 0:
            return []
        flagged = [
            hours[index + 1].index
            for index, diff in enumerate(diffs)
            if abs(diff - average) > self._z_threshold * deviation
        ]
        return flagged

    def _anomaly_minutes(
        self, minutes: list[_Bucket], hours: list[_Bucket]
    ) -> list[int]:
        hour_by_index = {bucket.index: bucket for bucket in hours}
        all_values = [value for bucket in minutes for value in bucket.values]
        global_mean = fmean(all_values)
        global_deviation = max(pstdev(all_values), 1e-6)
        flagged: list[int] = []
        for minute in minutes:
            value = minute.values[0]
            hour = hour_by_index.get(minute.index // 60)
            local_hit = (
                hour is not None
                and abs(value - hour.mean)
                > self._z_threshold * max(pstdev(hour.values), 1e-6)
            )
            global_hit = abs(value - global_mean) > self._z_threshold * global_deviation
            if local_hit or global_hit:
                flagged.append(minute.index)
        return flagged

    @staticmethod
    def _segments(indices: list[int]) -> list[tuple[int, int]]:
        if not indices:
            return []
        segments: list[tuple[int, int]] = []
        start = previous = indices[0]
        for index in indices[1:]:
            if index == previous + 1:
                previous = index
                continue
            segments.append((start, previous))
            start = previous = index
        segments.append((start, previous))
        return segments

    def _detail_hours(
        self,
        hours: list[_Bucket],
        segments: list[tuple[int, int]],
        change_points: list[int],
    ) -> list[int]:
        touched = set(change_points)
        for start, end in segments:
            for offset in range(-1, 2):
                touched.add(start + offset)
                touched.add(end + offset)
        return sorted(touched)

    @staticmethod
    def _raw_points(
        minutes: list[_Bucket], segments: list[tuple[int, int]]
    ) -> list[list[float]]:
        wanted = {
            index
            for start, end in segments
            for index in range(start, end + 1)
        }
        return [
            [bucket.index, round(bucket.values[0], 1)]
            for bucket in minutes
            if bucket.index in wanted
        ]

    def _render(
        self,
        ordered: list[Point],
        days: list[_Bucket],
        hours: list[_Bucket],
        detail_hours: list[int],
        change_points: list[int],
        segments: list[tuple[int, int]],
        raw_points: list[list[float]],
    ) -> dict:
        hour_by_index = {bucket.index: bucket for bucket in hours}
        start = ordered[0].timestamp.astimezone(timezone.utc).isoformat()
        end = ordered[-1].timestamp.astimezone(timezone.utc).isoformat()
        return {
            "window": [start, end],
            "n": len(ordered),
            "day": [bucket.compact() for bucket in days],
            "hour": [
                hour_by_index[index].compact()
                for index in detail_hours
                if index in hour_by_index
            ],
            "anomaly": [
                [start_index, end_index, len(range(start_index, end_index + 1))]
                for start_index, end_index in segments
            ],
            "change": change_points,
            "raw": raw_points,
        }

    def _fit_budget(
        self,
        content: dict,
        days: list[_Bucket],
        hours: list[_Bucket],
        detail_hours: list[int],
        change_points: list[int],
        segments: list[tuple[int, int]],
        raw_points: list[list[float]],
    ) -> dict:
        step = 1
        while self._estimate(content) > self._token_budget and step < 64:
            content["raw"] = raw_points[::step]
            content["hour"] = [
                bucket.compact()
                for bucket in hours
                if bucket.index in detail_hours and bucket.index % step == 0
            ]
            step *= 2
        return content

    def _estimate(self, content: dict) -> int:
        serialized = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
        return math.ceil(len(serialized) / self._token_divisor)
