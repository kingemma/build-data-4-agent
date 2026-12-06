"""持久化轨迹存储：重启后仍可读取。"""

from __future__ import annotations

from core.governance.trace_feedback import AgentTrace
from core.infra.adapters import PersistentTraceStore


async def test_trace_store_survives_restart(tmp_path):
    database_url = f"sqlite+aiosqlite:///{tmp_path.as_posix()}/traces.db"
    store = PersistentTraceStore(database_url)
    await store.initialize()
    await store.add(
        AgentTrace(
            subject="agent-sales",
            tenant="acme",
            tool="search_context",
            params={"query": "订单"},
            fact_ids=["fact-1"],
            outcome_score=0.8,
        )
    )
    await store.close()

    reopened = PersistentTraceStore(database_url)
    await reopened.initialize()
    traces = await reopened.list(tenant="acme")
    assert len(traces) == 1
    assert traces[0].fact_ids == ["fact-1"]
    assert traces[0].outcome_score == 0.8
    await reopened.close()
