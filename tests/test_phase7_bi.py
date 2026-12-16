"""阶段 7：BI 问数与钻取、仪表盘持久化与 OTLP 导出链路。"""

from __future__ import annotations

from concurrent import futures
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.bi import BiService, BiStore
from core.context_gateway import bootstrap_gateway
from core.errors import ContractViolationError, PermissionDeniedError, PlatformError
from core.governance.audit import configure_otel_from_env, configure_production_otel

AS_OF = "2026-12-15T00:00:00Z"
ROOT = Path(__file__).resolve().parent.parent


async def test_bi_ask_persists_query_and_provenance(gateway):
    service = BiService(gateway=gateway.service, audit=gateway.service._audit)
    result = await service.ask(
        "各区域订单金额", token="token-sales-read", as_of=AS_OF
    )
    assert result["chart_type"] == "bar"
    assert result["dimensions"] == ["region"]
    values = sorted(row["value"] for row in result["rows"])
    assert values == [15500.0, 21800.0]
    assert result["provenance_ids"]
    assert result["query_id"].startswith("biq-")
    assert "device_id" in result["available_dimensions"]
    assert "day" in result["available_dimensions"]
    stored = service.get_query(result["query_id"], token="token-sales-read")
    assert stored["rows"] == result["rows"]
    assert stored["provenance_ids"] == result["provenance_ids"]
    # 另一租户无法读取该问数记录。
    with pytest.raises(PlatformError) as exc:
        service.get_query(result["query_id"], token="token-beta")
    assert exc.value.code == "BI_QUERY_NOT_FOUND"


async def test_bi_drill_with_row_filter_and_plan_replay(gateway):
    service = BiService(gateway=gateway.service, audit=gateway.service._audit)
    parent = await service.ask(
        "各区域订单金额", token="token-sales-read", as_of=AS_OF
    )
    drilled = await service.drill(
        parent["query_id"],
        dimension="day",
        token="token-sales-read",
        row={"region": "华东区"},
    )
    assert drilled["dimensions"] == ["day"]
    assert drilled["parent_query_id"] == parent["query_id"]
    assert drilled["drill_dimension"] == "day"
    assert {"dimension": "region", "value": "华东区"} in drilled["filters"]
    assert [row["value"] for row in drilled["rows"]] == [21800.0]
    replay = await gateway.service.replay_semantic_plan(
        drilled["plan"]["plan_id"], "token-sales-read"
    )
    assert replay["plan"]["plan_hash"] == drilled["plan"]["plan_hash"]

    with pytest.raises(PlatformError) as same:
        await service.drill(
            parent["query_id"], dimension="region", token="token-sales-read"
        )
    assert same.value.code == "BI_DRILL_DIMENSION_INVALID"
    with pytest.raises(PlatformError) as missing:
        await service.drill(parent["query_id"], dimension="", token="token-sales-read")
    assert missing.value.code == "BI_DRILL_DIMENSION_REQUIRED"
    with pytest.raises(PlatformError) as unknown:
        await service.drill(
            parent["query_id"], dimension="not-a-dim", token="token-sales-read"
        )
    assert unknown.value.code == "DIMENSION_NOT_FOUND"

    audit_tools = {row["tool"] for row in await gateway.service._audit.query(tenant="acme")}
    assert {"bi_ask", "bi_drill", "semantic_query"}.issubset(audit_tools)


async def test_bi_chart_types_and_scope_enforcement(gateway):
    service = BiService(gateway=gateway.service, audit=gateway.service._audit)
    kpi = await service.ask("订单量", token="token-sales-read", as_of=AS_OF)
    assert kpi["chart_type"] == "kpi"
    assert len(kpi["rows"]) == 1
    trend = await service.ask(
        "订单金额", token="token-sales-read", as_of=AS_OF, dimensions=["day"]
    )
    assert trend["chart_type"] == "line"
    with pytest.raises(PlatformError) as bad:
        await service.ask(
            "订单金额", token="token-sales-read", chart_type="radar"
        )
    assert bad.value.code == "INVALID_PARAMETER"
    with pytest.raises(PlatformError) as empty:
        await service.ask("  ", token="token-sales-read")
    assert empty.value.code == "BI_QUESTION_REQUIRED"
    with pytest.raises(PermissionDeniedError):
        await service.ask("订单金额", token="token-no-scope", as_of=AS_OF)
    audit_rows = await gateway.service._audit.query(tenant="acme")
    assert any(
        row["tool"] == "bi_ask" and row["decision"] == "deny" for row in audit_rows
    )
    # 租户隔离：beta 只能看到自己的问数记录，acme 历史不泄漏 beta 记录。
    beta = await service.ask("订单金额", token="token-beta", as_of=AS_OF)
    beta_history = service.list_queries(token="token-beta")
    acme_history = service.list_queries(token="token-sales-read")
    assert all(item["query_id"] != kpi["query_id"] for item in beta_history)
    assert all(item["query_id"] != beta["query_id"] for item in acme_history)


async def test_bi_dashboard_crud_persistence_and_refresh(gateway):
    service = BiService(gateway=gateway.service, audit=gateway.service._audit)
    created = await service.create_dashboard(
        {
            "name": "经营看板",
            "description": "订单与区域",
            "widgets": [
                {
                    "widget_id": "w-amount",
                    "title": "区域订单金额",
                    "question": "各区域订单金额",
                    "dimensions": ["region"],
                    "chart_type": "bar",
                    "as_of": AS_OF,
                },
                {
                    "widget_id": "w-count",
                    "title": "订单量",
                    "question": "订单量",
                    "chart_type": "kpi",
                    "as_of": AS_OF,
                },
            ],
        },
        token="token-admin",
    )
    assert created["dashboard_id"].startswith("dash-")
    assert created["revision"] == 1
    assert created["owner"] == "admin"

    # 新 store 实例读取同一 SQLite 文件，验证持久化。
    persisted = BiService(
        gateway=gateway.service,
        audit=gateway.service._audit,
        store=BiStore(),
    ).get_dashboard(created["dashboard_id"], token="token-sales-read")
    assert len(persisted["widgets"]) == 2

    updated = await service.update_dashboard(
        created["dashboard_id"],
        {"name": "经营看板 v2", "widgets": [created["widgets"][0]]},
        token="token-admin",
    )
    assert updated["revision"] == 2
    assert updated["name"] == "经营看板 v2"
    assert len(updated["widgets"]) == 1

    refreshed = await service.refresh_dashboard(
        created["dashboard_id"], token="token-sales-read"
    )
    assert len(refreshed["results"]) == 1
    assert sorted(row["value"] for row in refreshed["results"][0]["rows"]) == [
        15500.0,
        21800.0,
    ]

    with pytest.raises(PlatformError) as cross:
        service.get_dashboard(created["dashboard_id"], token="token-beta")
    assert cross.value.code == "BI_DASHBOARD_NOT_FOUND"
    with pytest.raises(ContractViolationError):
        await service.create_dashboard(
            {
                "name": "非法看板",
                "widgets": [
                    {"widget_id": "dup", "title": "a", "question": "订单量"},
                    {"widget_id": "dup", "title": "b", "question": "订单量"},
                ],
            },
            token="token-admin",
        )
    deleted = await service.delete_dashboard(
        created["dashboard_id"], token="token-admin"
    )
    assert deleted["deleted"] is True
    with pytest.raises(PlatformError) as gone:
        service.get_dashboard(created["dashboard_id"], token="token-admin")
    assert gone.value.code == "BI_DASHBOARD_NOT_FOUND"

    audit_tools = {row["tool"] for row in await gateway.service._audit.query(tenant="acme")}
    assert {
        "bi_dashboard_upsert",
        "bi_dashboard_refresh",
        "bi_dashboard_delete",
    }.issubset(audit_tools)


async def test_bi_admin_api_end_to_end(gateway):
    client = TestClient(create_admin_app(gateway))
    sales = {"X-Auth-Token": "token-sales-read"}
    admin = {"X-Auth-Token": "token-admin"}
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    status_resp = client.get("/api/v1/bi/status", headers=sales)
    assert status_resp.status_code == 200
    assert status_resp.json()["metrics"]
    assert any(item["name"] == "region" for item in status_resp.json()["dimensions"])

    ask_resp = client.post(
        "/api/v1/bi/ask",
        headers=sales,
        json={"question": "各区域订单金额", "as_of": AS_OF},
    )
    assert ask_resp.status_code == 200, ask_resp.text
    body = ask_resp.json()
    assert body["chart_type"] == "bar"
    assert len(body["rows"]) == 2

    drill_resp = client.post(
        f"/api/v1/bi/queries/{body['query_id']}/drill",
        headers=sales,
        json={"dimension": "day", "row": {"region": "北美区"}},
    )
    assert drill_resp.status_code == 200, drill_resp.text
    assert drill_resp.json()["rows"][0]["value"] == 15500.0

    history = client.get("/api/v1/bi/queries", headers=sales)
    assert history.status_code == 200
    assert len(history.json()["queries"]) >= 2
    detail = client.get(
        f"/api/v1/bi/queries/{body['query_id']}", headers=sales
    )
    assert detail.status_code == 200
    assert detail.json()["rows"] == body["rows"]

    dashboard_payload = {
        "name": "API 看板",
        "description": "端到端",
        "widgets": [
            {
                "widget_id": "w1",
                "title": "区域金额",
                "question": "各区域订单金额",
                "chart_type": "bar",
                "as_of": AS_OF,
            }
        ],
    }
    denied_create = client.post(
        "/api/v1/bi/dashboards", headers=sales, json=dashboard_payload
    )
    assert denied_create.status_code == 403
    created = client.post(
        "/api/v1/bi/dashboards", headers=admin, json=dashboard_payload
    )
    assert created.status_code == 201, created.text
    dashboard_id = created.json()["dashboard_id"]
    listed = client.get("/api/v1/bi/dashboards", headers=sales)
    assert listed.status_code == 200
    assert any(item["dashboard_id"] == dashboard_id for item in listed.json()["dashboards"])
    refreshed = client.post(
        f"/api/v1/bi/dashboards/{dashboard_id}/refresh", headers=sales, json={}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["results"][0]["rows"]
    updated = client.put(
        f"/api/v1/bi/dashboards/{dashboard_id}",
        headers=admin,
        json={"name": "API 看板 v2"},
    )
    assert updated.status_code == 200
    assert updated.json()["revision"] == 2
    removed = client.delete(f"/api/v1/bi/dashboards/{dashboard_id}", headers=admin)
    assert removed.status_code == 204
    missing = client.get(
        f"/api/v1/bi/dashboards/{dashboard_id}", headers=sales
    )
    assert missing.status_code == 404


def test_otlp_exporter_from_env_exports_span_over_grpc():
    grpc = pytest.importorskip("grpc")
    trace_proto = pytest.importorskip(
        "opentelemetry.proto.collector.trace.v1.trace_service_pb2"
    )
    trace_grpc = pytest.importorskip(
        "opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc"
    )

    received: list[object] = []

    class Collector(trace_grpc.TraceServiceServicer):
        def Export(self, request, context):  # noqa: N802 - grpc 生成方法名
            received.extend(request.resource_spans)
            return trace_proto.ExportTraceServiceResponse()

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    trace_grpc.add_TraceServiceServicer_to_server(Collector(), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        assert configure_otel_from_env(None) is None
        provider = configure_production_otel(
            f"http://127.0.0.1:{port}", batch=False
        )
        tracer = provider.get_tracer("phase7-otlp")
        with tracer.start_as_current_span("phase7.otlp.smoke"):
            pass
        for _ in range(50):
            if received:
                break
            import time

            time.sleep(0.05)
        assert received, "OTLP collector 未收到 span"
        span_names = [
            span.name
            for resource_span in received
            for scope_span in resource_span.scope_spans
            for span in scope_span.spans
        ]
        assert "phase7.otlp.smoke" in span_names
    finally:
        server.stop(grace=0)


def test_phase7_compose_otlp_and_frontend_wiring():
    compose = (ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    otel_config = (ROOT / "infra" / "otel-config.yaml").read_text(encoding="utf-8")
    nginx_conf = (ROOT / "web" / "nginx.conf").read_text(encoding="utf-8")
    api_dockerfile = (ROOT / "infra" / "Dockerfile.api").read_text(encoding="utf-8")
    client_source = (ROOT / "web" / "src" / "api" / "client.ts").read_text(
        encoding="utf-8"
    )
    view_source = (ROOT / "web" / "src" / "views" / "BiView.vue").read_text(
        encoding="utf-8"
    )
    router_source = (ROOT / "web" / "src" / "router" / "index.ts").read_text(
        encoding="utf-8"
    )
    menu_source = (ROOT / "web" / "src" / "App.vue").read_text(encoding="utf-8")

    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in compose
    assert "http://otel-collector:4317" in compose
    assert "otelhttp" in otel_config or "otlphttp" in otel_config
    assert "OTEL_BACKEND_ENDPOINT" in otel_config
    for service in ("kafka:", "minio:", "qdrant:", "graphiti:", "tempo:"):
        assert service in compose
    assert "http://admin-api:8000" in nginx_conf
    assert "proxy_pass $admin_api_upstream$request_uri" in nginx_conf
    assert "resolver 127.0.0.11" in nginx_conf
    assert "COPY config/ config/" in api_dockerfile
    assert "COPY third_party/fastmcp/" in api_dockerfile
    assert "httpx>=0.28,<1" in api_dockerfile
    assert "askBi" in client_source and "drillBi" in client_source
    assert "下钻" in view_source and "仪表盘" in view_source
    assert "/bi" in router_source
    assert "BI 问数" in menu_source
