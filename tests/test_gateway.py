"""MCP 工具行为：每条 fact 带血缘与有效期，as_of 按 event_time 过滤。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from core.auth_context import auth_context
from core.contract_validation import validate
from core.errors import FactNotFoundError


async def test_search_context_returns_provenance_bounded_package(gateway):
    package = await gateway.service.search_context("华东区", "token-sales-read", token_budget=4000)

    validate(package, "context_package.schema.json")
    assert package["facts"]
    assert package["trust_boundary"] == "untrusted_external_data"
    assert package["budget"]["token_used"] <= package["budget"]["token_limit"]
    for fact in package["facts"]:
        assert fact["provenance"]
        assert fact["valid_from"] < fact["valid_to"]
        assert fact["metric_urn"].startswith("urn:metric:")


async def test_as_of_uses_event_time_not_ingest_time(gateway):
    package = await gateway.service.search_context(
        "订单", "token-sales-read",
        as_of=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
    )
    event_ids = {fact["provenance"][0] for fact in package["facts"]}
    assert event_ids == {
        "01JQ0000000000000000000001", "01JQ0000000000000000000002"
    }


async def test_get_fact_and_explain_provenance(gateway):
    result = await gateway.service.get_fact("fact-01JQ0000000000000000000001", "token-sales-read")
    assert result["fact"]["fact_id"] == "fact-01JQ0000000000000000000001"
    assert result["lineage"]["source_id"] == "airbyte:salesforce:orders"
    assert result["lineage"]["adapter"] == "airbyte"

    provenance = await gateway.service.explain_provenance(
        "fact-01JQ0000000000000000000001", "token-sales-read"
    )
    nodes = [node["node"] for node in provenance["chain"]]
    assert nodes[:2] == ["fact", "metric_definition"]
    assert {"unified_event", "source", "raw_payload"}.issubset(nodes)


async def test_unknown_fact_is_not_found(gateway):
    with pytest.raises(FactNotFoundError):
        await gateway.service.get_fact("fact-does-not-exist", "token-sales-read")


async def test_fastmcp_call_returns_context_package(gateway):
    with auth_context("token-sales-read"):
        result = await gateway.mcp.call_tool(
            "search_context", {"query": "订单"}
        )
    assert result.content[0].type == "text"
    structured = json.loads(result.content[0].text)
    validate(structured, "context_package.schema.json")
    assert structured["facts"]


async def test_query_timeseries_returns_compressed_segment_contract(gateway):
    segment = await gateway.service.query_timeseries(
        entity_ref={"type": "order", "id": "order-1001"},
        metric_urn="urn:metric:event_observed:v1",
        window={
            "start": "2026-12-01T00:00:00Z",
            "end": "2026-12-02T23:59:59Z",
        },
        granularity="day",
        auth_token="token-sales-read",
    )
    validate(segment, "compressed_segment.schema.json")
    assert segment["modality"] == "timeseries"
    assert segment["sampling_strategy"]["name"] == "m0_bucket_count"
    assert segment["source_event_ids"] == ["01JQ0000000000000000000001"]
