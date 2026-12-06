"""bi-temporal：默认按 event_time，回答"当时知道什么"时按 ingest_time。"""

from __future__ import annotations

import sys
from datetime import datetime, timezone

import pytest

from core.errors import PlatformError
from core.temporal_memory import InMemoryTemporalMemory, TemporalRecord
from core.temporal_memory.graphiti import GraphitiTemporalMemory


def make_record(**overrides) -> TemporalRecord:
    defaults = {
        "record_id": "01JQ0000000000000000000001",
        "tenant": "acme",
        "text": "order-1001 金额 12000",
        "entity_type": "order",
        "entity_id": "order-1001",
        "valid_from": datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
        "valid_to": datetime(2026, 12, 2, 10, tzinfo=timezone.utc),
        "recorded_at": datetime(2026, 12, 1, 10, 0, 5, tzinfo=timezone.utc),
        "source_event_ids": ["01JQ0000000000000000000001"],
    }
    defaults.update(overrides)
    return TemporalRecord(**defaults)


async def test_valid_time_filter():
    memory = InMemoryTemporalMemory()
    await memory.add(make_record())

    assert await memory.recall(
        tenant="acme", query="order", valid_at=datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    )
    assert not await memory.recall(
        tenant="acme", query="order", valid_at=datetime(2026, 12, 5, tzinfo=timezone.utc)
    )


async def test_recorded_time_filter_answers_what_we_knew():
    memory = InMemoryTemporalMemory()
    await memory.add(make_record())
    await memory.add(
        make_record(
            record_id="01JQ0000000000000000000006",
            entity_id="device-2001",
            text="device-2001 离线",
            recorded_at=datetime(2026, 12, 3, 9, tzinfo=timezone.utc),
        )
    )
    before = await memory.recall(
        tenant="acme", query="", recorded_at=datetime(2026, 12, 2, tzinfo=timezone.utc)
    )
    after = await memory.recall(
        tenant="acme", query="", recorded_at=datetime(2026, 12, 4, tzinfo=timezone.utc)
    )
    assert len(before) == 1
    assert len(after) == 2


async def test_tenant_isolation_and_missing_tenant():
    memory = InMemoryTemporalMemory()
    await memory.add(make_record())
    assert not await memory.recall(tenant="beta", query="订单")
    with pytest.raises(ValueError):
        await memory.add(make_record(tenant=""))


async def test_gateway_recall_as_known_at(gateway):
    results = await gateway.service.recall_as_known_at(
        "", datetime(2026, 12, 2, tzinfo=timezone.utc), "token-sales-read"
    )
    assert results
    assert all(
        result["recorded_at"] <= "2026-12-02T00:00:00+00:00" for result in results
    )
    assert not any(
        result["record_id"] == "01JQ0000000000000000000006" for result in results
    )


async def test_graphiti_adapter_fails_closed_without_sdk(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setitem(sys.modules, "graphiti_core.nodes", None)
    adapter = GraphitiTemporalMemory(object())
    with pytest.raises(PlatformError, match="graphiti-core"):
        await adapter.add(make_record())
