"""Agentic Tracing v2：版本化契约、span 链、策略决策与列级血缘回流。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from core.contract_validation import validate
from core.context_gateway import bootstrap_gateway
from core.governance import AgentTraceV2
from core.identity import Identity, LocalTokenIssuer


def _trace(**kwargs) -> AgentTraceV2:
    payload = {
        "subject": "agent-sales",
        "tenant": "acme",
        "tool": "search_context",
        "session_id": "0" * 32,
        "span_id": "0" * 16,
    }
    payload.update(kwargs)
    return AgentTraceV2(**payload)


def test_v2_trace_matches_versioned_contract():
    trace = _trace()
    document = trace.model_dump(mode="json")

    assert document["contract_version"] == "v2"
    validate(document, "agent_trace_v2.schema.json")

    with pytest.raises(ValidationError):
        _trace(outcome_score=1.5)


async def test_gateway_records_v2_trace_with_lineage(gateway):
    package = await gateway.service.search_context("订单金额", "token-sales-read")
    traces = await gateway.service._trace_feedback.traces_v2(
        tenant="acme", tool="search_context"
    )

    assert traces
    latest = traces[-1]
    validate(latest.model_dump(mode="json"), "agent_trace_v2.schema.json")
    assert latest.session_id
    assert latest.span_id
    assert latest.fact_ids == [fact["fact_id"] for fact in package["facts"]]
    assert "analytics.sales.orders" in latest.asset_refs
    assert "analytics.sales.orders.amount" in latest.column_ids


async def test_v2_trace_records_column_policy_denial(gateway, tmp_path: Path):
    from core.governance.data_policy import DataPolicyStore

    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    store.replace(
        {"sales:read": {"columns": {"analytics.sales.orders": {"deny": ["amount"]}}}}
    )
    gateway.service._permissions._data_policy_store = store

    await gateway.service.search_context("订单金额", "token-sales-read")
    traces = await gateway.service._trace_feedback.traces_v2(
        tenant="acme", tool="search_context"
    )

    assert any(
        decision.kind == "column" and decision.decision == "deny"
        for decision in traces[-1].policy_decisions
    )


async def test_v2_trace_carries_obo_subject(monkeypatch):
    secret = "x" * 32
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", secret)
    gateway = await bootstrap_gateway()
    try:
        issuer = LocalTokenIssuer(
            secret=secret, issuer="domain-platform", audience="domain-platform-web"
        )
        token = issuer.issue(
            Identity(subject="agent", tenant="acme", scopes=frozenset({"sales:read"})),
            on_behalf_of=Identity(
                subject="user", tenant="acme", scopes=frozenset({"sales:read"})
            ),
        )

        await gateway.service.search_context("订单金额", token)
        traces = await gateway.service._trace_feedback.traces_v2(
            tenant="acme", tool="search_context"
        )

        assert traces[-1].obo_subject == "user"
        assert traces[-1].effective_scopes == ["sales:read"]
    finally:
        await gateway.service._audit.close()


async def test_v2_trace_persists_and_reloads(tmp_path: Path):
    from core.temporal_memory import InMemoryTemporalMemory
    from core.governance import TraceFeedbackLoop
    from core.infra.adapters import PersistentTraceStore

    database_url = f"sqlite+aiosqlite:///{(tmp_path / 'traces.db').as_posix()}"
    first = PersistentTraceStore(database_url)
    await first.initialize()
    feedback = TraceFeedbackLoop(first, InMemoryTemporalMemory())
    trace = _trace()
    await feedback.record_v2(trace)

    reopened = PersistentTraceStore(database_url)
    await reopened.initialize()
    traces = await reopened.list_v2(tenant="acme")
    assert len(traces) == 1
    assert traces[0].trace_id == trace.trace_id
    await first.close()
    await reopened.close()
