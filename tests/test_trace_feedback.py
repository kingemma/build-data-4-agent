"""轨迹回流：写入 bi-temporal 记忆并影响后续召回排序。"""

from __future__ import annotations

from datetime import datetime, timezone

from core.contract_validation import validate
from core.governance import AgentTrace
from core.temporal_memory import InMemoryTemporalMemory


async def test_trace_record_written_to_temporal_memory(gateway):
    first = await gateway.service.search_context("订单", "token-sales-read")
    traces = await gateway.service._trace_feedback.traces(
        tenant="acme", tool="search_context"
    )
    assert traces
    validate(traces[-1].model_dump(mode="json"), "trace.schema.json")
    assert traces[-1].fact_ids == [fact["fact_id"] for fact in first["facts"]]

    remembered = await gateway.service._temporal_memory.recall(
        tenant="acme", query="search_context"
    )
    assert remembered


async def test_feedback_boost_reorders_facts():
    from core.context_gateway import bootstrap_gateway
    from core.governance import InMemoryTraceStore, TraceFeedbackLoop

    gateway = await bootstrap_gateway()
    service = gateway.service
    memory = InMemoryTemporalMemory()
    service._temporal_memory = memory
    service._trace_feedback = TraceFeedbackLoop(InMemoryTraceStore(), memory)

    package = await service.search_context("订单", "token-sales-read")
    assert len(package["facts"]) >= 2
    target = package["facts"][-1]["fact_id"]
    await service._trace_feedback.record(
        AgentTrace(
            subject="evaluator",
            tenant="acme",
            tool="search_context",
            params={"query": "订单"},
            fact_ids=[target],
            outcome_score=1.0,
        )
    )
    boosted = await service.search_context("订单", "token-sales-read")
    assert boosted["facts"][0]["fact_id"] == target


async def test_outcome_score_bounds_are_enforced():
    import pydantic

    with __import__("pytest").raises(pydantic.ValidationError):
        AgentTrace(
            subject="a", tenant="acme", tool="search_context", outcome_score=1.5,
            occurred_at=datetime.now(timezone.utc),
        )
