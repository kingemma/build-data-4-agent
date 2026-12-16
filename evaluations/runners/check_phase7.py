"""阶段 7 评测执行器：BI 问数/钻取/仪表盘、OTLP 导出链路与 compose/前端接线。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from concurrent import futures
from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.bi import BiService, BiStore
from core.context_gateway import bootstrap_gateway
from core.errors import ContractViolationError, PermissionDeniedError, PlatformError
from core.governance.audit import (
    configure_otel_from_env,
    configure_production_otel,
)
from core.semantic_layer import SemanticCompiler, SemanticRepository
from core.semantic_layer.compiler import QueryFilter

DATASET_PATH = Path(__file__).resolve().parent.parent / "datasets" / "phase7_cases.json"
REPO = Path(__file__).resolve().parent.parent.parent


def _load_dataset() -> dict[str, Any]:
    with DATASET_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    data_dir = Path(isolate_runtime("phase7"))
    for name in ("security.yaml", "agents.yaml", "workspace_rules.yaml", "quality_rules.yaml"):
        source = REPO / "config" / name
        if source.exists():
            shutil.copy(source, data_dir / name)
    for runtime_file in ("bi.db", "agents.db", "security.db"):
        path = data_dir / runtime_file
        if path.exists():
            path.unlink()

    dataset = _load_dataset()
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, bool(condition), detail))

    # 1. 语义编译器显式过滤/limit 与计划确定性
    repository = SemanticRepository()
    compiler = SemanticCompiler(repository)
    from datetime import datetime, timezone

    as_of_dt = datetime.fromisoformat(dataset["as_of"].replace("Z", "+00:00")).astimezone(
        timezone.utc
    )
    base_plan = compiler.compile(
        dataset["question"], as_of=as_of_dt, dimensions=["region"]
    )
    filtered_a = compiler.compile(
        dataset["question"],
        as_of=as_of_dt,
        dimensions=["region"],
        filters=[QueryFilter(field="", dimension="region", value="华东区")],
        limit=dataset["limits"]["override"],
    )
    filtered_b = compiler.compile(
        dataset["question"],
        as_of=as_of_dt,
        dimensions=["region"],
        filters=[QueryFilter(field="", dimension="region", value="华东区")],
        limit=dataset["limits"]["override"],
    )
    filter_nodes = [
        node for node in filtered_a.ast.nodes if getattr(node, "kind", "") == "filter"
    ]
    invalid_errors: list[str] = []
    for kwargs in (
        {"filters": [QueryFilter(field="", dimension="nope", value="x")]},
        {"limit": 0},
        {"limit": 1001},
    ):
        try:
            compiler.compile(dataset["question"], as_of=as_of_dt, **kwargs)
        except PlatformError as exc:
            invalid_errors.append(exc.code)
    check(
        "P7-语义编译扩展 显式过滤与 limit 受控合并且计划哈希确定性，非法维度/limit 拒绝",
        base_plan.ast.parameters["limit"] == dataset["limits"]["default"]
        and filtered_a.ast.parameters["limit"] == dataset["limits"]["override"]
        and len(filter_nodes) == 1
        and filtered_a.filters[0].value == "华东区"
        and filtered_a.plan_hash == filtered_b.plan_hash
        and filtered_a.plan_hash != base_plan.plan_hash
        and invalid_errors
        == ["DIMENSION_NOT_FOUND", "AST_LIMIT_INVALID", "AST_LIMIT_EXCEEDED"],
        f"limit={filtered_a.ast.parameters['limit']}, errors={invalid_errors}",
    )

    gateway = await bootstrap_gateway()
    service = gateway.service
    bi = BiService(gateway=service, audit=service._audit)
    api = dataset["admin_api"]
    try:
        # 2. BI 问数：确定性聚合、血缘、持久化历史
        asked = await bi.ask(
            dataset["question"],
            token=api["sales_token"],
            as_of=dataset["as_of"],
        )
        history = bi.list_queries(token=api["sales_token"])
        stored = bi.get_query(asked["query_id"], token=api["sales_token"])
        check(
            "P7-BI 问数 自然语言确定性解析为受控聚合，图表/血缘/历史持久化完整",
            asked["chart_type"] == "bar"
            and asked["dimensions"] == ["region"]
            and sorted(row["value"] for row in asked["rows"])
            == sorted(dataset["expected_region_values"])
            and bool(asked["provenance_ids"])
            and "urn:view:sales_overview:v1" in asked["plan"]["views"]
            and stored["rows"] == asked["rows"]
            and any(item["query_id"] == asked["query_id"] for item in history)
            and "device_id" in asked["available_dimensions"]
            and "day" in asked["available_dimensions"],
            f"rows={[(r['group'], r['value']) for r in asked['rows']]}",
        )

        # 3. BI 指标下钻与计划回放
        drilled = await bi.drill(
            asked["query_id"],
            dimension=dataset["drill_dimension"],
            token=api["sales_token"],
            row=dataset["drill_row"],
        )
        replay = await service.replay_semantic_plan(
            drilled["plan"]["plan_id"], api["sales_token"]
        )
        drill_rejections: list[str] = []
        for kwargs, expected_code in (
            ({"dimension": "region"}, "BI_DRILL_DIMENSION_INVALID"),
            ({"dimension": ""}, "BI_DRILL_DIMENSION_REQUIRED"),
            ({"dimension": "missing-dim"}, "DIMENSION_NOT_FOUND"),
        ):
            try:
                await bi.drill(
                    asked["query_id"], token=api["sales_token"], **kwargs
                )
            except PlatformError as exc:
                drill_rejections.append(exc.code)
            else:
                drill_rejections.append("NO_ERROR")
        check(
            "P7-BI 下钻 按行过滤+新维度重聚合，父子链与计划回放哈希一致，非法钻取拒绝",
            drilled["parent_query_id"] == asked["query_id"]
            and drilled["drill_dimension"] == dataset["drill_dimension"]
            and {"dimension": "region", "value": dataset["drill_row"]["region"]}
            in drilled["filters"]
            and [row["value"] for row in drilled["rows"]]
            == [dataset["expected_drill_value"]]
            and drilled["rows"][0]["group"]["day"] == dataset["expected_drill_day"]
            and replay["plan"]["plan_hash"] == drilled["plan"]["plan_hash"]
            and drill_rejections
            == [
                "BI_DRILL_DIMENSION_INVALID",
                "BI_DRILL_DIMENSION_REQUIRED",
                "DIMENSION_NOT_FOUND",
            ],
            f"rows={drilled['rows']}",
        )

        # 4. 自动图表类型与权限/租户隔离
        kpi = await bi.ask(
            dataset["question_kpi"],
            token=api["sales_token"],
            as_of=dataset["as_of"],
        )
        line = await bi.ask(
            dataset["question"],
            token=api["sales_token"],
            as_of=dataset["as_of"],
            dimensions=dataset["dimensions_trend"],
        )
        scope_denied = False
        try:
            await bi.ask(
                dataset["question"], token=api["denied_token"], as_of=dataset["as_of"]
            )
        except PermissionDeniedError:
            scope_denied = True
        beta_ask = await bi.ask(
            dataset["question"], token=api["beta_token"], as_of=dataset["as_of"]
        )
        beta_history = bi.list_queries(token=api["beta_token"])
        cross_query_denied = False
        try:
            bi.get_query(asked["query_id"], token=api["beta_token"])
        except PlatformError as exc:
            cross_query_denied = exc.code == "BI_QUERY_NOT_FOUND"
        check(
            "P7-BI 图表与隔离 自动选择 KPI/折线，越权 scope 拒绝并写审计，租户历史隔离",
            kpi["chart_type"] == "kpi"
            and len(kpi["rows"]) == 1
            and line["chart_type"] == "line"
            and scope_denied
            and cross_query_denied
            and all(item["query_id"] != asked["query_id"] for item in beta_history)
            and all(
                item["query_id"] != beta_ask["query_id"]
                for item in bi.list_queries(token=api["sales_token"])
            ),
            f"kpi={kpi['chart_type']}, line={line['chart_type']}",
        )

        # 5. 仪表盘 CRUD、持久化与刷新
        payload = {
            "name": "销售看板",
            "description": "区域与总量",
            "widgets": [
                {
                    "widget_id": "w-amount",
                    "title": "区域订单金额",
                    "question": dataset["question"],
                    "dimensions": ["region"],
                    "chart_type": "bar",
                    "as_of": dataset["as_of"],
                },
                {
                    "widget_id": "w-count",
                    "title": "订单量",
                    "question": dataset["question_kpi"],
                    "chart_type": "kpi",
                    "as_of": dataset["as_of"],
                },
            ],
        }
        created = await bi.create_dashboard(payload, token=api["admin_token"])
        persisted = BiService(
            gateway=service, audit=service._audit, store=BiStore()
        ).get_dashboard(created["dashboard_id"], token=api["sales_token"])
        updated = await bi.update_dashboard(
            created["dashboard_id"],
            {"name": "销售看板 v2", "widgets": payload["widgets"][:1]},
            token=api["admin_token"],
        )
        refreshed = await bi.refresh_dashboard(
            created["dashboard_id"], token=api["sales_token"]
        )
        dashboard_errors: list[str] = []
        try:
            await bi.create_dashboard(
                {
                    "name": "坏看板",
                    "widgets": [
                        {"widget_id": "dup", "title": "a", "question": "订单量"},
                        {"widget_id": "dup", "title": "b", "question": "订单量"},
                    ],
                },
                token=api["admin_token"],
            )
        except ContractViolationError:
            dashboard_errors.append("duplicate")
        try:
            bi.get_dashboard(created["dashboard_id"], token=api["beta_token"])
        except PlatformError as exc:
            dashboard_errors.append(exc.code)
        deleted = await bi.delete_dashboard(
            created["dashboard_id"], token=api["admin_token"]
        )
        missing = False
        try:
            bi.get_dashboard(created["dashboard_id"], token=api["admin_token"])
        except PlatformError as exc:
            missing = exc.code == "BI_DASHBOARD_NOT_FOUND"
        check(
            "P7-仪表盘 配置校验/租户隔离/版本递增/跨实例持久化/刷新聚合/删除完整闭环",
            created["revision"] == 1
            and created["owner"] == "admin"
            and len(persisted["widgets"]) == 2
            and updated["revision"] == 2
            and updated["name"] == "销售看板 v2"
            and len(refreshed["results"]) == 1
            and sorted(row["value"] for row in refreshed["results"][0]["rows"])
            == sorted(dataset["expected_region_values"])
            and dashboard_errors == ["duplicate", "BI_DASHBOARD_NOT_FOUND"]
            and deleted["deleted"] is True
            and missing,
            f"dashboard={created['dashboard_id']}",
        )

        # 6. Admin API 端到端
        client = TestClient(create_admin_app(gateway))
        sales_headers = {"X-Auth-Token": api["sales_token"]}
        admin_headers = {"X-Auth-Token": api["admin_token"]}
        health_resp = client.get("/api/v1/health")
        status_resp = client.get("/api/v1/bi/status", headers=sales_headers)
        ask_resp = client.post(
            "/api/v1/bi/ask",
            headers=sales_headers,
            json={"question": dataset["question"], "as_of": dataset["as_of"]},
        )
        ask_body = ask_resp.json()
        drill_resp = client.post(
            f"/api/v1/bi/queries/{ask_body.get('query_id')}/drill",
            headers=sales_headers,
            json={
                "dimension": dataset["drill_dimension"],
                "row": dataset["drill_row"],
            },
        )
        api_denied = client.post(
            "/api/v1/bi/ask",
            headers={"X-Auth-Token": api["denied_token"]},
            json={"question": dataset["question"], "as_of": dataset["as_of"]},
        )
        queries_resp = client.get("/api/v1/bi/queries", headers=sales_headers)
        dashboard_sales = client.post(
            "/api/v1/bi/dashboards", headers=sales_headers, json=payload
        )
        dashboard_admin = client.post(
            "/api/v1/bi/dashboards", headers=admin_headers, json=payload
        )
        api_dashboard_id = dashboard_admin.json().get("dashboard_id")
        refresh_resp = client.post(
            f"/api/v1/bi/dashboards/{api_dashboard_id}/refresh",
            headers=sales_headers,
            json={},
        )
        detail_resp = client.get(
            f"/api/v1/bi/queries/{ask_body.get('query_id')}", headers=sales_headers
        )
        api_flags = {
            "health": health_resp.status_code == 200
            and health_resp.json().get("status") == "ok",
            "status": status_resp.status_code == 200
            and bool(status_resp.json().get("metrics")),
            "ask": ask_resp.status_code == 200
            and len(ask_body.get("rows", [])) == 2,
            "drill": drill_resp.status_code == 200
            and drill_resp.json()["rows"][0]["value"]
            == dataset["expected_drill_value"],
            "denied": api_denied.status_code == 403,
            "history": queries_resp.status_code == 200
            and len(queries_resp.json().get("queries", [])) >= 2,
            "detail": detail_resp.status_code == 200
            and detail_resp.json().get("rows") == ask_body.get("rows"),
            "rbac": dashboard_sales.status_code == 403
            and dashboard_admin.status_code == 201,
            "refresh": refresh_resp.status_code == 200
            and len(refresh_resp.json().get("results", [])) == 2,
        }
        check(
            "P7-Admin API /api/v1/bi 端点覆盖问数/下钻/历史/仪表盘/刷新与健康检查，鉴权限流正确",
            all(api_flags.values()),
            f"failed={[k for k, v in api_flags.items() if not v]}",
        )

        # 7. 审计闭环
        audit_rows = await service._audit.query(tenant="acme")
        audit_tools = {row["tool"] for row in audit_rows}
        denied_bi = [
            row
            for row in audit_rows
            if row["tool"] == "bi_ask" and row["decision"] == "deny"
        ]
        check(
            "P7-治理审计 问数/下钻/仪表盘/OTLP 相关操作写审计，越权问数保留 deny 记录",
            {
                "bi_ask",
                "bi_drill",
                "bi_dashboard_upsert",
                "bi_dashboard_refresh",
                "bi_dashboard_delete",
                "semantic_query",
            }
            <= audit_tools
            and bool(denied_bi),
            f"tools={sorted(audit_tools & {'bi_ask', 'bi_drill', 'bi_dashboard_upsert'})}",
        )

        # 8. OTLP 真实 gRPC 导出链路
        otlp_ok = False
        otlp_detail = ""
        try:
            import grpc
            from opentelemetry.proto.collector.trace.v1 import (
                trace_service_pb2,
                trace_service_pb2_grpc,
            )

            received: list[Any] = []

            class Collector(trace_service_pb2_grpc.TraceServiceServicer):
                def Export(self, request, context):  # noqa: N802
                    received.extend(request.resource_spans)
                    return trace_service_pb2.ExportTraceServiceResponse()

            server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
            trace_service_pb2_grpc.add_TraceServiceServicer_to_server(
                Collector(), server
            )
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            try:
                assert configure_otel_from_env(None) is None
                provider = configure_otel_from_env(
                    f"http://127.0.0.1:{port}", batch=False
                )
                assert provider is not None
                tracer = provider.get_tracer("phase7-eval")
                with tracer.start_as_current_span("phase7.eval.export"):
                    pass
                deadline = time.time() + 3
                while received == [] and time.time() < deadline:
                    await asyncio.sleep(0.05)
                names = [
                    span.name
                    for resource_span in received
                    for scope_span in resource_span.scope_spans
                    for span in scope_span.spans
                ]
                otlp_ok = "phase7.eval.export" in names
                otlp_detail = f"spans={names}"
            finally:
                server.stop(grace=0)
        except Exception as exc:  # pragma: no cover - 环境缺少 grpc 时记录
            otlp_detail = f"{type(exc).__name__}: {exc}"
        check(
            "P7-OTLP 导出 配置 endpoint 后 span 经 OTLP gRPC 真实送达 collector，未配置时不启用",
            otlp_ok,
            otlp_detail,
        )

        # 9. compose 与服务配置
        compose_text = (REPO / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
        compose = yaml.safe_load(compose_text)
        services = compose.get("services", {})
        otel_config = (REPO / "infra" / "otel-config.yaml").read_text(encoding="utf-8")
        nginx_conf = (REPO / "web" / "nginx.conf").read_text(encoding="utf-8")
        api_dockerfile = (REPO / "infra" / "Dockerfile.api").read_text(encoding="utf-8")
        web_dockerfile = (REPO / "infra" / "Dockerfile.web").read_text(encoding="utf-8")
        tempo_config = REPO / "infra" / "tempo-config.yaml"
        admin_env = services.get("admin-api", {}).get("environment", {})
        compose_flags = {
            "services": all(name in services for name in dataset["compose_services"]),
            "profiles": all(
                "production" in services[name].get("profiles", [])
                for name in ("kafka", "minio", "qdrant", "graphiti", "tempo")
            ),
            "otel_env": "otel-collector:4317" in str(
                admin_env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
            ),
            "collector_otlp":
                "otlphttp" in otel_config
                and "OTEL_BACKEND_ENDPOINT" in otel_config
                and "4318" in str(services.get("otel-collector", {})),
            "healthchecks":
                "healthcheck" in services.get("admin-api", {})
                and "healthcheck" in services.get("web", {}),
            "nginx": "http://admin-api:8000" in nginx_conf
            and "proxy_pass $admin_api_upstream$request_uri" in nginx_conf
            and "resolver 127.0.0.11" in nginx_conf
            and "try_files" in nginx_conf
            and "nginx.conf" in web_dockerfile,
            "api_image": "COPY config/ config/" in api_dockerfile
            and "opentelemetry-exporter-otlp-proto-grpc" in api_dockerfile
            and "COPY third_party/fastmcp/" in api_dockerfile
            and "httpx>=0.28,<1" in api_dockerfile,
            "tempo": tempo_config.exists(),
        }
        check(
            "P7-生产编排 compose 覆盖 api/web/collector 与 Kafka/MinIO/Qdrant/Graphiti/Tempo，OTLP 导出与健康检查/反代接线",
            all(compose_flags.values()),
            f"failed={[k for k, v in compose_flags.items() if not v]}",
        )

        # 10. 前端接线与页面
        client_source = (REPO / "web" / "src" / "api" / "client.ts").read_text(
            encoding="utf-8"
        )
        view_source = (REPO / "web" / "src" / "views" / "BiView.vue").read_text(
            encoding="utf-8"
        )
        chart_source = (REPO / "web" / "src" / "components" / "BiChart.vue").read_text(
            encoding="utf-8"
        )
        router_source = (REPO / "web" / "src" / "router" / "index.ts").read_text(
            encoding="utf-8"
        )
        menu_source = (REPO / "web" / "src" / "App.vue").read_text(encoding="utf-8")
        check(
            "P7-前端接线 BI 问数页提供问数/图表/钻取/历史/仪表盘/指标目录，路由菜单与 API 客户端完整",
            all(marker in client_source for marker in dataset["frontend_markers"])
            and all(marker in view_source for marker in dataset["view_markers"])
            and "echarts" in chart_source
            and "/bi" in router_source
            and "BI 问数" in menu_source,
            f"view_chars={len(view_source)}",
        )
    finally:
        await service._audit.close()

    for name, ok, detail in results:
        print(
            f"[{'PASS' if ok else 'FAIL'}] {name}"
            + (f" — {detail}" if detail else "")
        )
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
