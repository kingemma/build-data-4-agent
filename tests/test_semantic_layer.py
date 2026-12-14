"""语义层：声明式指标、自然语言解析、真实数值与源字段血缘。"""

from __future__ import annotations

from datetime import datetime, timezone

from core.contract_validation import validate
from core.semantic_layer import SemanticRepository


def test_repository_has_five_core_metrics_and_two_entities():
    repository = SemanticRepository()
    assert len(repository.core_metrics) == 5
    assert len({metric.metric_urn for metric in repository.core_metrics}) == 5
    assert repository.entity("order").display_name == "订单"
    assert repository.entity("device").display_name == "设备"


def test_metric_resolution_uses_aliases_only():
    repository = SemanticRepository()
    assert repository.resolve_metric("订单金额").metric_urn == "urn:metric:order_amount:v1"
    assert repository.resolve_metric("设备在线率").metric_urn == "urn:metric:device_online_rate:v1"
    assert repository.resolve_metric("无关提问") is None


def test_mapping_valid_from_is_honored():
    repository = SemanticRepository()
    mappings = repository.mappings_for(
        "urn:metric:order_amount:v1",
        "urn:schema:order:v1",
        datetime(2025, 1, 1, tzinfo=timezone.utc),
    )
    assert mappings == []


def test_field_mapping_carries_asset_reference():
    repository = SemanticRepository()
    mappings = repository.mappings_for(
        "urn:metric:order_amount:v1",
        "urn:schema:order:v1",
        datetime(2026, 2, 1, tzinfo=timezone.utc),
    )
    assert mappings[0].asset_ref == "analytics.sales.orders"


async def test_metric_fact_has_real_value_and_hidden_physical_fields(gateway):
    package = await gateway.service.search_context("订单金额", "token-sales-read")
    validate(package, "context_package.schema.json")

    fact = next(
        item for item in package["facts"]
        if item["metric_urn"] == "urn:metric:order_amount:v1"
    )
    assert fact["value"] == 37300.0
    assert len(fact["provenance"]) == 3
    assert "订单金额" in fact["claim"]
    assert "amount" not in fact["claim"]


async def test_explain_provenance_expands_to_source_field(gateway):
    package = await gateway.service.search_context("订单金额", "token-sales-read")
    fact = next(
        item for item in package["facts"]
        if item["metric_urn"] == "urn:metric:order_amount:v1"
    )
    provenance = await gateway.service.explain_provenance(
        fact["fact_id"], "token-sales-read"
    )

    fields = [
        node["id"] for node in provenance["chain"] if node["node"] == "field_mapping"
    ]
    assert "amount" in fields
    assert any(node["node"] == "metric_definition" for node in provenance["chain"])


async def test_explain_provenance_expands_to_asset_and_column(gateway):
    package = await gateway.service.search_context("订单金额", "token-sales-read")
    fact = next(
        item for item in package["facts"]
        if item["metric_urn"] == "urn:metric:order_amount:v1"
    )
    provenance = await gateway.service.explain_provenance(
        fact["fact_id"], "token-sales-read"
    )

    assert {"node": "asset", "id": "analytics.sales.orders"} in provenance["chain"]
    assert any(
        node["node"] == "column"
        and node["id"] == "analytics.sales.orders.amount"
        for node in provenance["chain"]
    )
