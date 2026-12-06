"""契约先行：所有输入输出必须通过 JSON Schema 校验。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from adapters.business_system.fixture_adapter import FixtureBusinessSystemAdapter
from core.contract_validation import load_tool_whitelist, validate
from core.errors import ContractViolationError
from core.models import ACL, EntityRef, Fact, SourceProvenance, UnifiedEvent


async def test_fixture_events_conform_to_contract():
    events = [event async for event in FixtureBusinessSystemAdapter().fetch()]
    assert events
    for event in events:
        validate(event.model_dump(mode="json"), "unified_event.schema.json")


def test_ingest_time_before_event_time_is_rejected():
    with pytest.raises(ValueError, match="ingest_time"):
        UnifiedEvent(
            source_id="airbyte:salesforce:orders",
            source_type="business_system",
            event_time=datetime(2026, 12, 2, tzinfo=timezone.utc),
            ingest_time=datetime(2026, 12, 1, tzinfo=timezone.utc),
            entity_ref=EntityRef(type="order", id="order-1"),
            payload_schema="urn:schema:order:v1",
            payload_ref="s3://bucket/raw/1.json",
            provenance=SourceProvenance(
                adapter="airbyte", connector_version="2.1.3", upstream_cursor="cursor"
            ),
            acl=ACL(tenant="acme", scopes=["sales:read"]),
        )


def test_naive_datetime_is_rejected():
    with pytest.raises(ValueError, match="带时区"):
        UnifiedEvent(
            source_id="airbyte:salesforce:orders",
            source_type="business_system",
            event_time=datetime(2026, 12, 2),
            ingest_time=datetime(2026, 12, 2),
            entity_ref=EntityRef(type="order", id="order-1"),
            payload_schema="urn:schema:order:v1",
            payload_ref="s3://bucket/raw/1.json",
            provenance=SourceProvenance(
                adapter="airbyte", connector_version="2.1.3", upstream_cursor="cursor"
            ),
            acl=ACL(tenant="acme", scopes=["sales:read"]),
        )


def test_fact_without_provenance_is_rejected():
    with pytest.raises(ValueError, match="provenance"):
        Fact(
            claim="test", metric_urn="urn:metric:event_observed:v1",
            valid_from=datetime(2026, 12, 1, tzinfo=timezone.utc),
            valid_to=datetime(2026, 12, 2, tzinfo=timezone.utc),
            provenance=[], confidence=1.0,
        )


async def test_context_package_schema_rejects_missing_provenance(gateway):
    package = await gateway.service.search_context("订单", "token-sales-read")
    package["facts"][0].pop("provenance")
    with pytest.raises(ContractViolationError):
        validate(package, "context_package.schema.json")


def test_tool_whitelist_never_exposes_auth_token():
    whitelist = load_tool_whitelist()
    assert whitelist["auth"]["mode"] == "transport_injected"
    for tool in whitelist["tools"]:
        assert "auth_token" not in tool["params"]
        assert "auth_token" not in tool["required_params"]
