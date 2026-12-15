"""M3 DoD 执行器。用法：uv run python evaluations/runners/check_m3.py"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from core.context_gateway import bootstrap_gateway
from core.errors import PlatformError
from core.governance import AgentTrace, InjectionGuard
from core.governance.evaluation_metrics import METRIC_NAMES, MetricObservation
from core.governance.trace_feedback import InMemoryTraceStore, TraceFeedbackLoop
from core.temporal_memory import InMemoryTemporalMemory


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    isolate_runtime("m3")
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    gateway = await bootstrap_gateway()
    service = gateway.service

    denied = 0
    # list_capabilities 按 §4.3 对任意已认证身份开放，不计入越权用例。
    calls = [
        lambda: service.search_context("订单", "token-no-scope"),
        lambda: service.get_fact("fact-01JQ0000000000000000000001", "token-no-scope"),
        lambda: service.query_timeseries(
            {"type": "order", "id": "order-1001"}, "urn:metric:order_count:v1",
            {"start": "2026-12-01T00:00:00Z", "end": "2026-12-02T00:00:00Z"},
            "day", "token-no-scope",
        ),
        lambda: service.describe_video("camera-1", "token-no-scope"),
        lambda: service.replay_trajectory("trace-m2-001", "token-no-scope"),
        lambda: service.explain_provenance("fact-01JQ0000000000000000000001", "token-no-scope"),
    ]
    for call in calls:
        try:
            await call()
        except PlatformError:
            denied += 1
    block_rate = denied / len(calls)
    check(
        "M3-DoD-1a 越权拦截率 100%",
        block_rate == 1.0,
        f"{denied}/{len(calls)}",
    )

    case_path = Path("evaluations/datasets/red_team_cases.json")
    with case_path.open(encoding="utf-8") as handle:
        cases = json.load(handle)["cases"]
    guard = InjectionGuard()
    red_team_ok = all(
        bool(guard.inspect(case["text"])) == case["expect_suspicious"] for case in cases
    )
    check(
        "M3-DoD-1b 注入防护通过红队用例集",
        red_team_ok,
        f"cases={len(cases)}",
    )

    first = await service.search_context("订单", "token-sales-read")
    target = first["facts"][-1]["fact_id"]
    memory = InMemoryTemporalMemory()
    service._temporal_memory = memory
    service._trace_feedback = TraceFeedbackLoop(InMemoryTraceStore(), memory)
    await service._trace_feedback.record(
        AgentTrace(
            subject="m3-eval", tenant="acme", tool="search_context",
            params={"query": "订单"}, fact_ids=[target], outcome_score=1.0,
        )
    )
    recalled = await memory.recall(tenant="acme", query="search_context")
    reordered = await service.search_context("订单", "token-sales-read")
    check(
        "M3-DoD-2 轨迹回流可被检索并影响召回",
        bool(recalled) and reordered["facts"][0]["fact_id"] == target,
        f"traces={len(recalled)}",
    )

    for name in METRIC_NAMES:
        service._metrics.record(
            MetricObservation(name=name, milestone="M3", value=1.0)
        )
    summary = service._metrics.summary()
    check(
        "M3-DoD-3 五项评测指标可展示",
        len(summary["metrics"]) == 5
        and all(item["value"] is not None for item in summary["metrics"]),
    )

    from core.governance import configure_otel

    exporter = InMemorySpanExporter()
    configure_otel(exporter)
    await service.search_context("订单金额", "token-sales-read")
    span_names = {span.name for span in exporter.get_finished_spans()}
    check(
        "M3-DoD-4 OTel 覆盖 MCP → 语义层 → 存储",
        {
            "mcp.search_context",
            "semantic.resolve",
            "storage.event_store.search",
        }.issubset(span_names),
        f"spans={sorted(span_names)}",
    )

    check(
        "M3-DoD-5 离线脚本与前端产物齐备",
        all(
            Path(path).exists()
            for path in (
                "scripts/clone_third_party.sh", "scripts/build_third_party.sh",
                "scripts/verify_offline.sh", "scripts/dev_up.sh",
                "web/dist/index.html", "infra/docker-compose.yml",
            )
        ),
    )

    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
