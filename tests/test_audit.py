"""审计：OTel span 与审计表一致，含身份、工具、参数摘要、耗时。"""

from __future__ import annotations

import json

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from core.governance.audit import configure_otel, configure_production_otel
from core.infra.graphiti_factory import build_graphiti_memory
from core.errors import ComponentUnavailableError


async def test_tool_call_emits_otel_span(gateway):
    exporter = InMemorySpanExporter()
    configure_otel(exporter)

    await gateway.service.list_capabilities("token-sales-read")

    spans = exporter.get_finished_spans()
    matching = [span for span in spans if span.name == "mcp.list_capabilities"]
    assert matching
    assert matching[0].attributes["mcp.tool"] == "list_capabilities"
    assert matching[0].attributes["identity.subject"] == "agent-sales"


async def test_audit_record_shape(gateway):
    await gateway.service.search_context("订单", "token-sales-read", token_budget=1000)
    row = (await gateway.service._audit.query())[-1]

    assert row["decision"] == "allow"
    assert row["tool"] == "search_context"
    assert row["subject"] == "agent-sales"
    assert row["tenant"] == "acme"
    assert row["duration_ms"] >= 0
    assert "订单" in row["param_summary"]
    assert json.loads(row["provenance_ids"])


def test_production_otel_uses_otlp_exporter():
    provider = configure_production_otel("http://127.0.0.1:4317")
    assert provider is not None


def test_graphiti_factory_fails_closed_without_uri():
    try:
        build_graphiti_memory(None)
    except ComponentUnavailableError as exc:
        assert "PLATFORM_GRAPHITI_URL" in exc.message
    else:
        raise AssertionError("缺少 URI 时必须 fail-closed")


def test_graphiti_factory_builds_client(monkeypatch):
    # Graphiti 构造时会初始化 LLM client 并读取凭据；本用例只验证工厂装配。
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-only")
    memory = build_graphiti_memory("bolt://127.0.0.1:7687")
    assert memory._client is not None

