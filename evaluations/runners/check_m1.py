"""M1 DoD 执行器。用法：uv run python evaluations/runners/check_m1.py"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone

from core.compression.timeseries import Point, TimeseriesCompressor
from core.contract_validation import validate
from core.context_gateway import bootstrap_gateway
from core.semantic_layer import SemanticRepository


def build_points() -> list[Point]:
    start = datetime(2026, 11, 25, tzinfo=timezone.utc)
    points: list[Point] = []
    for index in range(10080):
        value = 100 + 5 * math.sin(index / 1440 * 2 * math.pi)
        if 3000 <= index <= 3010:
            value = 300 + (index - 3000)
        if 7000 <= index <= 7005:
            value = -150
        points.append(Point(start + timedelta(minutes=index), value))
    return points


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    isolate_runtime("m1")
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    repository = SemanticRepository()
    check(
        "M1-DoD-1 5 个核心指标声明式定义并纳入 Git",
        len(repository.core_metrics) == 5,
        f"metrics={len(repository.core_metrics)}",
    )

    points = build_points()
    segment = TimeseriesCompressor().compress(points, intent="order_amount")
    validate(segment.model_dump(mode="json"), "compressed_segment.schema.json")
    check(
        "M1-DoD-2 10080 点压缩到 ≤400 tokens 且异常段不漏",
        segment.token_estimate <= 400 and len(segment.content["anomaly"]) >= 2,
        f"tokens={segment.token_estimate}, anomalies={segment.content['anomaly']}",
    )

    gateway = await bootstrap_gateway()
    service = gateway.service
    package = await service.search_context("订单金额", "token-sales-read")
    fact = next(
        item for item in package["facts"]
        if item["metric_urn"] == "urn:metric:order_amount:v1"
    )
    provenance = await service.explain_provenance(fact["fact_id"], "token-sales-read")
    fields = [
        node["id"] for node in provenance["chain"] if node["node"] == "field_mapping"
    ]
    check(
        "M1-DoD-3 explain_provenance 展开到源字段",
        "amount" in fields,
        f"fields={fields}",
    )

    as_of_package = await service.search_context(
        "订单",
        "token-sales-read",
        as_of=datetime(2026, 12, 1, 12, tzinfo=timezone.utc),
    )
    event_ids = {fact["provenance"][0] for fact in as_of_package["facts"]}
    check(
        "M1-DoD-4 时间过滤默认按 event_time",
        event_ids == {"01JQ0000000000000000000001", "01JQ0000000000000000000002"},
        f"events={sorted(event_ids)}",
    )

    remembered = await service.recall_as_known_at(
        "", datetime(2026, 12, 2, tzinfo=timezone.utc), "token-sales-read"
    )
    future_record_absent = all(
        item["record_id"] != "01JQ0000000000000000000006" for item in remembered
    )
    check(
        "M1-附加 bi-temporal 按 ingest_time 回答当时已知",
        bool(remembered) and future_record_absent,
        f"records={len(remembered)}",
    )

    from core.governance.evaluation_metrics import MetricObservation

    service._metrics.record(
        MetricObservation(
            name="timeseries_anomaly_recall", milestone="M1",
            value=1.0 if results[1][1] else 0.0,
            detail=f"tokens={segment.token_estimate}",
        )
    )

    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
