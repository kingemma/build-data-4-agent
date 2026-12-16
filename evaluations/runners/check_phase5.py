"""阶段 5 能力评测执行器：连接器框架、ODS/DWD/DWS/DIM/ADS 分层管线、expectations、DAG 调度与 Bundle。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.catalog.volume import VolumeStore
from core.context_gateway import bootstrap_gateway
from core.errors import ContractViolationError, PlatformError
from core.pipeline import (
    ConnectorDefinition,
    ConnectorStore,
    Expectation,
    ExpectationSeverity,
    PipelineDocument,
    PipelineService,
    PipelineStore,
    RunStatus,
    cron_matches,
    evaluate_expectation,
    execute_pipeline,
    fetch_connector_records,
    next_run_after,
    parse_cron,
    verify_bundle_file,
)
from core.quality import QualityService, QualityStore
from core.quality.rules import QualityRuleStore

DATASET_PATH = Path(__file__).resolve().parent.parent / "datasets" / "phase5_cases.json"
REPO = Path(__file__).resolve().parent.parent.parent
UTC = timezone.utc


def _load_dataset() -> dict[str, Any]:
    with DATASET_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class _FakeAudit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def record(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


def _write_orders(volumes: VolumeStore, records: list[dict[str, Any]], volume: str, path: str, tenant: str) -> None:
    content = "\n".join(json.dumps(item, ensure_ascii=False) for item in records).encode("utf-8")
    volumes.add_file(
        tenant=tenant,
        volume=volume,
        path=path,
        content=content,
        media_type="application/x-ndjson",
        created_by="eval",
    )


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    data_dir = Path(isolate_runtime("phase5"))
    for name, source in (
        ("pipelines.yaml", REPO / "config" / "pipelines.yaml"),
        ("connectors.yaml", REPO / "config" / "connectors.yaml"),
        ("quality_rules.yaml", REPO / "config" / "quality_rules.yaml"),
    ):
        target = data_dir / name
        if not target.exists():
            shutil.copy(source, target)
    os.environ["PLATFORM_PIPELINES_PATH"] = str(data_dir / "pipelines.yaml")
    os.environ["PLATFORM_CONNECTORS_PATH"] = str(data_dir / "connectors.yaml")
    os.environ["PLATFORM_QUALITY_RULES_PATH"] = str(data_dir / "quality_rules.yaml")
    os.environ["PLATFORM_PIPELINE_INPUT_DIR"] = str(data_dir / "inputs")
    (data_dir / "inputs").mkdir(parents=True, exist_ok=True)
    # 评测重复运行保持幂等：每轮清理运行时 SQLite/物化表
    for runtime_file in ("pipelines.db", "quality.db"):
        path = data_dir / runtime_file
        if path.exists():
            path.unlink()

    dataset = _load_dataset()
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, bool(condition), detail))

    logical = _parse_time(dataset["logical_date"])

    # 1. 声明式配置与 fail-closed
    pipeline_document = PipelineStore().load_document()
    layers = pipeline_document.pipelines[0].layers
    bad_config_raised = False
    try:
        PipelineDocument.model_validate(
            {
                "version": "1.0.0",
                "pipelines": [
                    {
                        "pipeline_id": "bad",
                        "name": "bad",
                        "source_connector": "c",
                        "layers": [{"layer_id": "x", "layer": "dwd"}],
                    }
                ],
            }
        )
    except Exception:
        bad_config_raised = True
    secret_rejected = False
    try:
        ConnectorDefinition.model_validate(
            {
                "connector_id": "c",
                "name": "c",
                "type": "http",
                "config": {"url": "https://example.com", "password": "inline"},
            }
        )
    except Exception:
        secret_rejected = True
    missing_store_raised = False
    try:
        PipelineStore(data_dir / "missing.yaml").load_document()
    except ContractViolationError:
        missing_store_raised = True
    check(
        "P5-声明式配置 连接器/管线 YAML 校验通过，含 ODS→DWD→DIM→DWS→ADS 分层，非法/缺文件 fail-closed",
        len(pipeline_document.pipelines) == 2
        and [layer.layer.value for layer in layers] == ["ods", "dwd", "dim", "dws", "ads"]
        and layers[4].operations[0].op == "join"
        and bad_config_raised
        and secret_rejected
        and missing_store_raised,
        f"pipelines={len(pipeline_document.pipelines)}, layers={[l.layer.value for l in layers]}",
    )

    # 2. cron 解析与下一次触发
    cron_case = dataset["cron"]
    parse_cron(cron_case["expression"])
    invalid_cron = False
    try:
        parse_cron("not a cron")
    except ValueError:
        invalid_cron = True
    check(
        "P5-调度表达式 5 字段 cron 匹配/下次触发正确，非法表达式拒绝",
        cron_matches(cron_case["expression"], _parse_time(cron_case["match_time"]))
        and not cron_matches(cron_case["expression"], _parse_time(cron_case["no_match_time"]))
        and next_run_after(cron_case["expression"], _parse_time(cron_case["next_after"])).isoformat()
        == cron_case["expected_next"]
        and invalid_cron,
        f"next={cron_case['expected_next']}",
    )

    # 3. 连接器框架：volume / file / http 与路径安全
    volumes = VolumeStore(data_dir / "volumes")
    volume_cfg = dataset["volume"]
    _write_orders(
        volumes,
        dataset["orders"],
        volume_cfg["volume"],
        volume_cfg["path"],
        volume_cfg["tenant"],
    )
    connectors_store = ConnectorStore()
    volume_connector = connectors_store.get_connector("connector-orders-volume")
    volume_records = await fetch_connector_records(
        volume_connector,
        tenant=volume_cfg["tenant"],
        volume_store=volumes,
        input_root=data_dir / "inputs",
    )
    file_name = dataset["connector_file"]
    (data_dir / "inputs" / file_name).write_text(
        json.dumps({"records": dataset["orders"][:2]}), encoding="utf-8"
    )
    file_connector = ConnectorDefinition(
        connector_id="eval-file",
        name="eval file",
        type="file",
        config={"path": file_name},
    )
    file_records = await fetch_connector_records(
        file_connector,
        tenant="acme",
        volume_store=volumes,
        input_root=data_dir / "inputs",
    )
    traversal_blocked = False
    try:
        await fetch_connector_records(
            file_connector.model_copy(update={"config": {"path": "../escape.json"}}),
            tenant="acme",
            volume_store=volumes,
            input_root=data_dir / "inputs",
        )
    except PlatformError as exc:
        traversal_blocked = exc.code == "CONNECTOR_FETCH_FAILED"
    http_case = dataset["http_records"]
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update({key.lower(): value for key, value in request.headers.items()})
        return httpx.Response(200, json=http_case["body"])

    os.environ["EVAL_CONNECTOR_TOKEN"] = "eval-token"
    http_connector = ConnectorDefinition(
        connector_id="eval-http",
        name="eval http",
        type="http",
        config={
            "url": "https://api.example.com/orders",
            "records_path": http_case["records_path"],
            "token_env": "EVAL_CONNECTOR_TOKEN",
        },
    )
    http_records = await fetch_connector_records(
        http_connector,
        tenant="acme",
        volume_store=volumes,
        input_root=data_dir / "inputs",
        http_transport=httpx.MockTransport(handler),
    )
    check(
        "P5-连接器框架 volume/file/http 统一读取记录，路径穿越拒绝，HTTP 令牌来自环境变量",
        len(volume_records) == len(dataset["orders"])
        and len(file_records) == 2
        and traversal_blocked
        and len(http_records) == 1
        and http_records[0]["order_id"] == "h1"
        and seen_headers.get("authorization") == "Bearer eval-token",
        f"volume={len(volume_records)}, file={len(file_records)}, http={len(http_records)}",
    )

    # 4. 分层执行引擎与 expectations
    definition = pipeline_document.pipelines[0]
    outcome = execute_pipeline(
        definition,
        dataset["orders"],
        logical_date=logical,
        executed_at=logical,
    )
    by_layer = {layer.layer_id: layer for layer in outcome.layers}
    counts = {layer_id: by_layer[layer_id].output_rows for layer_id in by_layer}
    aggregates = {row["region"]: row for row in by_layer["dws_region_sales"].rows}
    ads_rows = {row["region"]: row for row in by_layer["ads_region_sales"].rows}
    reference = _parse_time("2026-12-15T01:00:00Z")
    sample_rows = [
        {"id": 1, "value": 5, "code": "AB-1", "status": "open", "ts": "2026-12-15T00:00:00Z"},
        {"id": 2, "value": 150, "code": "bad", "status": "closed", "ts": "2026-12-14T00:00:00Z"},
        {"id": 3, "value": None, "code": "AB-2", "status": "open", "ts": "bad-time"},
    ]
    expectation_checks = [
        evaluate_expectation(
            Expectation(expectation_id="r", type="range", column="value", params={"min": 0, "max": 100}),
            "l",
            sample_rows,
            reference_time=reference,
            fallback_time=reference,
        ).status
        == "failed",
        evaluate_expectation(
            Expectation(expectation_id="x", type="regex", column="code", params={"pattern": r"^AB-\d+$"}),
            "l",
            sample_rows,
            reference_time=reference,
            fallback_time=reference,
        ).status
        == "failed",
        evaluate_expectation(
            Expectation(
                expectation_id="a",
                type="accepted_values",
                column="status",
                params={"values": ["open", "closed"]},
            ),
            "l",
            sample_rows,
            reference_time=reference,
            fallback_time=reference,
        ).status
        == "passed",
        evaluate_expectation(
            Expectation(expectation_id="f", type="freshness", column="ts", params={"max_age_minutes": 30}),
            "l",
            sample_rows,
            reference_time=reference,
            fallback_time=reference,
        ).status
        == "failed",
    ]
    check(
        "P5-分层引擎 ODS/DWD/DIM/DWS/ADS 变换（清洗/去重/聚合/关联）与 expectations 判定正确",
        counts == dataset["expected_table_counts"]
        and north_ok(by_layer["dwd_orders"].rows)
        and aggregates["north"]["total_amount"] == 120.0
        and ads_rows["east"]["region_group"] == "东部"
        and all(item.status == "passed" for item in outcome.expectations)
        and all(expectation_checks),
        f"counts={counts}",
    )

    # 5. 服务执行、物化表、幂等与版本
    audit = _FakeAudit()
    quality = QualityService(
        event_store=None,
        payload_store=None,
        audit=audit,
        rule_store=QualityRuleStore(data_dir / "quality_rules.yaml"),
        store=QualityStore(data_dir / "quality.db"),
    )
    service = PipelineService(
        audit=audit,
        quality=quality,
        volume_store=volumes,
        input_root=data_dir / "inputs",
        bundle_dir=data_dir / "bundles",
    )
    run = await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="eval")
    first_slot = await service.run_pipeline(
        "pipeline-sales-orders", tenant="acme", actor="eval", logical_date=logical
    )
    repeat_slot = await service.run_pipeline(
        "pipeline-sales-orders", tenant="acme", actor="eval", logical_date=logical
    )
    table = service.get_table("acme", "pipeline-sales-orders", "ads_region_sales")
    pipeline_def = service.get_pipeline_definition("pipeline-sales-orders")
    updated = await service.upsert_pipeline(
        pipeline_def.model_copy(update={"name": "销售订单分层管线（升级）"}),
        tenant="acme",
        actor="eval",
    )
    check(
        "P5-管线运行 分层物化表落盘，同 logical_date 幂等返回同一运行，更新自动递增版本",
        run.status == RunStatus.SUCCEEDED
        and run.tables == dataset["expected_table_counts"]
        and table["table"]["row_count"] == 2
        and {row["region"] for row in table["rows"]} == {"north", "east"}
        and first_slot.run_id == repeat_slot.run_id
        and updated.version == pipeline_def.version + 1
        and any(row["tool"] == "pipeline_run" for row in audit.rows),
        f"run={run.run_id}, tables={run.tables}",
    )

    # 6. 脏数据 expectations 失败 -> 阻断物化、写质量告警与审计 deny
    previous_run_id = service.get_table("acme", "pipeline-sales-orders", "ods_orders")["table"]["run_id"]
    _write_orders(
        volumes,
        dataset["dirty_orders"],
        volume_cfg["volume"],
        volume_cfg["path"],
        volume_cfg["tenant"],
    )
    failed_run = await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="eval")
    after_table = service.get_table("acme", "pipeline-sales-orders", "ods_orders")
    expectation_alerts = [
        alert for alert in quality.list_alerts("acme") if alert.kind.value == "expectation"
    ]
    check(
        "P5-Expectations 阻断 脏数据导致运行失败且不覆盖既有物化表，生成质量告警与 deny 审计",
        failed_run.status == RunStatus.FAILED
        and failed_run.error is not None
        and "ods-order-id-not-null" in failed_run.error
        and failed_run.summary["materialized"] is False
        and failed_run.alert_ids
        and after_table["table"]["run_id"] == previous_run_id
        and len(after_table["rows"]) == 4
        and len(expectation_alerts) == len(failed_run.alert_ids)
        and all(alert.run_id == failed_run.run_id for alert in expectation_alerts)
        and any(
            row["tool"] == "pipeline_run" and row["decision"] == "deny"
            for row in audit.rows
        ),
        f"failed={failed_run.run_id}, alerts={len(expectation_alerts)}",
    )

    # 7. warn expectations 不阻断运行但写告警
    store = PipelineStore(data_dir / "pipelines.yaml")
    current = store.get_pipeline("pipeline-sales-orders")
    warn_layers = []
    for layer in current.layers:
        if layer.layer_id == "dwd_orders":
            expectations = [
                item.model_copy(update={"severity": ExpectationSeverity.WARN})
                for item in layer.expectations
            ]
            layer = layer.model_copy(update={"expectations": expectations})
        warn_layers.append(layer)
    store.upsert_pipeline(current.model_copy(update={"layers": warn_layers}), actor="eval")
    _write_orders(
        volumes,
        dataset["warn_orders"],
        volume_cfg["volume"],
        volume_cfg["path"],
        volume_cfg["tenant"],
    )
    warned = await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="eval")
    check(
        "P5-Warn Expectations 告警级失败允许运行成功并记录告警",
        warned.status == RunStatus.SUCCEEDED
        and bool(warned.warnings)
        and bool(warned.alert_ids)
        and warned.summary["failed_expectations"] >= 1,
        f"warnings={len(warned.warnings)}, alerts={len(warned.alert_ids)}",
    )

    # 8. DAG 拓扑执行、上游失败下游跳过与删除保护
    _write_orders(
        volumes,
        dataset["orders"],
        volume_cfg["volume"],
        volume_cfg["path"],
        volume_cfg["tenant"],
    )
    dag = await service.run_dag(
        tenant="acme", actor="eval", pipeline_ids=["pipeline-orders-anomaly-ads"]
    )
    anomaly_table = service.get_table(
        "acme", "pipeline-orders-anomaly-ads", "ads_anomaly_orders"
    )
    _write_orders(
        volumes,
        dataset["dirty_orders"],
        volume_cfg["volume"],
        volume_cfg["path"],
        volume_cfg["tenant"],
    )
    failed_dag = await service.run_dag(
        tenant="acme", actor="eval", pipeline_ids=["pipeline-orders-anomaly-ads"]
    )
    in_use_codes: list[str] = []
    for action in (
        service.delete_pipeline("pipeline-sales-orders", tenant="acme", actor="eval"),
        service.delete_connector("connector-orders-volume", tenant="acme", actor="eval"),
    ):
        try:
            await action
        except PlatformError as exc:
            in_use_codes.append(exc.code)
    check(
        "P5-DAG 调度 依赖闭包拓扑顺序执行，上游失败下游 skipped，被依赖管线/连接器禁止删除",
        dag.status == RunStatus.SUCCEEDED
        and [step.pipeline_id for step in dag.steps]
        == ["pipeline-sales-orders", "pipeline-orders-anomaly-ads"]
        and {row["order_id"] for row in anomaly_table["rows"]} == {"o2", "o3"}
        and failed_dag.status == RunStatus.FAILED
        and [step.status for step in failed_dag.steps]
        == [RunStatus.FAILED, RunStatus.SKIPPED]
        and failed_dag.steps[1].blocked_by == ["pipeline-sales-orders"]
        and in_use_codes == ["PIPELINE_IN_USE", "CONNECTOR_IN_USE"],
        f"dag_steps={len(dag.steps)}, failed_steps={[s.status.value for s in failed_dag.steps]}",
    )

    # 9. 调度器 tick 到期触发、重复 tick 幂等、状态 next_run
    _write_orders(
        volumes,
        dataset["orders"],
        volume_cfg["volume"],
        volume_cfg["path"],
        volume_cfg["tenant"],
    )
    not_due = await service.scheduler_tick(
        tenant="acme", actor="eval", now=_parse_time(cron_case["not_due_time"])
    )
    due = await service.scheduler_tick(
        tenant="acme", actor="eval", now=_parse_time(cron_case["tick_time"])
    )
    repeat = await service.scheduler_tick(
        tenant="acme", actor="eval", now=_parse_time(cron_case["tick_time"])
    )
    scheduler_status = service.scheduler_status(
        "acme", now=datetime(2026, 12, 15, 1, 0, tzinfo=UTC)
    )
    check(
        "P5-调度器 到期槽位触发 DAG，重复 tick 同一槽位不重复执行，状态输出 next_run/last_slot",
        not_due["due"] == []
        and due["due"] == ["pipeline-sales-orders"]
        and due["dag_run"] is not None
        and due["dag_run"]["status"] == "succeeded"
        and repeat["due"] == []
        and repeat["dag_run"] is None
        and scheduler_status["schedules"][0]["next_run_at"] == "2026-12-15T02:00:00+00:00"
        and any(row["tool"] == "pipeline_scheduler_tick" for row in audit.rows),
        f"due={due['due']}, executed={due['executed']}",
    )

    # 10. CI/CD Bundle 导出、校验、篡改检测与 CLI
    bundle = await service.create_bundle(
        tenant="acme",
        actor="eval",
        label=dataset["bundle"]["label"],
        version=dataset["bundle"]["version"],
    )
    bundle_file = data_dir / "bundles" / f"{bundle.bundle_id}.json"
    cli_valid = verify_bundle_file(bundle_file)
    tampered = bundle.model_dump(mode="json")
    tampered["content"]["pipelines"]["pipelines"][0]["name"] = "tampered"
    tampered_path = data_dir / "bundles" / "tampered.json"
    tampered_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    cli_tampered = verify_bundle_file(tampered_path)
    verified = await service.verify_bundle(bundle.bundle_id, tenant="acme", actor="eval")
    check(
        "P5-CI/CD Bundle 导出含连接器/管线/质量规则与校验和，可离线校验并检测篡改",
        bundle.manifest.artifact_counts == {
            "connectors": 2,
            "pipelines": 2,
            "quality_rules": 6,
        }
        and len(bundle.manifest.checksum) == 64
        and bundle_file.exists()
        and cli_valid["valid"] is True
        and cli_valid["expected_checksum"] == bundle.manifest.checksum
        and cli_tampered["valid"] is False
        and any("checksum" in issue for issue in cli_tampered["issues"])
        and verified["valid"] is True,
        f"bundle={bundle.bundle_id}, counts={bundle.manifest.artifact_counts}",
    )

    # 11. 租户隔离
    tenant_isolated = (
        service.list_tables("beta") == []
        and service.list_runs("beta") == []
        and service.list_bundles("beta") == []
    )
    hidden_table = False
    try:
        service.get_table("beta", "pipeline-sales-orders", "ads_region_sales")
    except PlatformError as exc:
        hidden_table = exc.code == "TABLE_NOT_FOUND"
    check(
        "P5-租户隔离 物化表/运行/Bundle 按租户隔离，跨租户不可见",
        tenant_isolated and hidden_table and quality.list_alerts("beta") == [],
        "beta 无可见管线数据",
    )

    # 12. Admin API + 前端接线
    restored = PipelineStore(data_dir / "pipelines.yaml").get_pipeline("pipeline-sales-orders")
    PipelineStore(data_dir / "pipelines.yaml").upsert_pipeline(
        definition.model_copy(
            update={
                "created_by": restored.created_by,
                "created_at": restored.created_at,
                "updated_at": restored.updated_at,
                "version": restored.version,
            }
        ),
        actor="eval",
    )
    gateway = await bootstrap_gateway()
    try:
        client = TestClient(create_admin_app(gateway))
        admin = {"X-Auth-Token": dataset["admin_api"]["admin_token"]}
        denied = {"X-Auth-Token": dataset["admin_api"]["denied_token"]}
        status_resp = client.get("/api/v1/pipelines/status", headers=admin)
        list_resp = client.get("/api/v1/pipelines", headers=admin)
        connectors_resp = client.get("/api/v1/connectors", headers=admin)
        denied_resp = client.get("/api/v1/pipelines", headers=denied)
        run_resp = client.post(
            "/api/v1/pipelines/pipeline-sales-orders/run",
            json={"logical_date": "2026-12-16T02:00:00Z"},
            headers=admin,
        )
        tables_resp = client.get("/api/v1/pipelines/tables", headers=admin)
        table_resp = client.get(
            "/api/v1/pipelines/tables/pipeline-sales-orders/ads_region_sales",
            headers=admin,
        )
        dag_resp = client.post(
            "/api/v1/pipelines/dag/run",
            json={"pipeline_ids": ["pipeline-orders-anomaly-ads"]},
            headers=admin,
        )
        tick_resp = client.post(
            "/api/v1/pipelines/scheduler/tick",
            json={"now": "2026-12-16T02:00:00Z"},
            headers=admin,
        )
        task_resp = client.post(
            "/api/v1/pipelines/bundles",
            json={"label": "api-eval"},
            headers=admin,
        )
        bundle_id = task_resp.json().get("bundle_id")
        verify_resp = client.post(
            f"/api/v1/pipelines/bundles/{bundle_id}/verify", headers=admin
        )
        conflict_resp = client.delete(
            "/api/v1/pipelines/pipeline-sales-orders", headers=admin
        )
        missing_resp = client.get("/api/v1/pipelines/not-exists", headers=admin)
        audit_resp = client.get("/api/v1/audit", headers=admin)
        audit_tools = {row.get("tool") for row in audit_resp.json()}
        router_source = Path("web/src/router/index.ts").read_text(encoding="utf-8")
        menu_source = Path("web/src/App.vue").read_text(encoding="utf-8")
        client_source = Path("web/src/api/client.ts").read_text(encoding="utf-8")
        view_source = Path("web/src/views/PipelinesView.vue").read_text(encoding="utf-8")
        layer_counts = status_resp.json().get("layer_counts", {})
        check(
            "P5-Admin API 与前端 管线/连接器/运行/DAG/调度/Bundle 端点鉴权与审计完整，前端路由菜单接入",
            status_resp.status_code == 200
            and layer_counts == dataset["admin_api"]["expected_layer_counts"]
            and list_resp.status_code == 200
            and connectors_resp.status_code == 200
            and denied_resp.status_code == 403
            and run_resp.status_code == 200
            and run_resp.json()["status"] == "succeeded"
            and tables_resp.status_code == 200
            and table_resp.status_code == 200
            and len(table_resp.json()["rows"]) == 2
            and dag_resp.status_code == 200
            and dag_resp.json()["status"] == "succeeded"
            and tick_resp.status_code == 200
            and task_resp.status_code == 201
            and verify_resp.status_code == 200
            and verify_resp.json()["valid"] is True
            and conflict_resp.status_code == 409
            and missing_resp.status_code == 404
            and {
                "pipeline_run",
                "pipeline_dag_run",
                "pipeline_scheduler_tick",
                "bundle_create",
                "bundle_verify",
            }
            <= audit_tools
            and "/pipelines" in router_source
            and "数据管线" in menu_source
            and "/pipelines" in client_source
            and "调度 Tick" in view_source,
            f"layers={layer_counts}, run={run_resp.json().get('status')}, bundle={bundle_id}",
        )
    finally:
        await gateway.service._audit.close()

    for name, ok, detail in results:
        print(
            f"[{'PASS' if ok else 'FAIL'}] {name}"
            + (f" — {detail}" if detail else "")
        )
    return 0 if all(ok for _, ok, _ in results) else 1


def north_ok(rows: list[dict[str, Any]]) -> bool:
    north = [row for row in rows if row["region"] == "north"]
    return (
        len(north) == 1
        and north[0]["amount"] == 120.0
        and abs(north[0]["amount_with_tax"] - 135.6) < 1e-9
        and north[0]["normalized_status"] == "paid"
    )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
