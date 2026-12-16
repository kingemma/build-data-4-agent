"""阶段 5：连接器框架、ODS/DWD/DWS/DIM/ADS 声明式管线、expectations、DAG 调度与 CI/CD Bundle。"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.catalog.volume import VolumeStore
from core.context_gateway import bootstrap_gateway
from core.errors import ContractViolationError, PlatformError
from core.pipeline import (
    ConnectorDefinition,
    Expectation,
    ExpectationSeverity,
    PipelineDefinition,
    PipelineRuntimeStore,
    PipelineService,
    PipelineStore,
    PipelineDocument,
    RunStatus,
    TriggerType,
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

REPO = Path(__file__).resolve().parent.parent
CONNECTORS = REPO / "config" / "connectors.yaml"
PIPELINES = REPO / "config" / "pipelines.yaml"
RULES = REPO / "config" / "quality_rules.yaml"
UTC = timezone.utc


def _records() -> list[dict]:
    return [
        {
            "order_id": "o1",
            "region": "north",
            "amount": 100.0,
            "quantity": 2,
            "status": "PAID",
            "updated_at": "2026-12-14T09:00:00Z",
            "is_anomaly": False,
        },
        {
            "order_id": "o1",
            "region": "north",
            "amount": 120.0,
            "quantity": 2,
            "status": "paid",
            "updated_at": "2026-12-14T10:00:00Z",
            "is_anomaly": False,
        },
        {
            "order_id": "o2",
            "region": "south",
            "amount": 50.0,
            "quantity": 1,
            "status": "cancelled",
            "updated_at": "2026-12-14T09:00:00Z",
            "is_anomaly": True,
        },
        {
            "order_id": "o3",
            "region": "east",
            "amount": 80.0,
            "quantity": 3,
            "status": "paid",
            "updated_at": "2026-12-14T09:30:00Z",
            "is_anomaly": True,
        },
    ]


def _write_volume(volumes: VolumeStore, records: list[dict], tenant: str = "acme") -> None:
    content = "\n".join(json.dumps(item, ensure_ascii=False) for item in records).encode(
        "utf-8"
    )
    volumes.add_file(
        tenant=tenant,
        volume="sales/business/orders",
        path="orders.jsonl",
        content=content,
        media_type="application/x-ndjson",
    )


def _env_files(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    connectors = tmp_path / "connectors.yaml"
    pipelines = tmp_path / "pipelines.yaml"
    rules = tmp_path / "quality_rules.yaml"
    shutil.copy(CONNECTORS, connectors)
    shutil.copy(PIPELINES, pipelines)
    shutil.copy(RULES, rules)
    monkeypatch.setenv("PLATFORM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PLATFORM_PIPELINE_INPUT_DIR", str(tmp_path / "inputs"))
    monkeypatch.setenv("PLATFORM_PIPELINES_PATH", str(pipelines))
    monkeypatch.setenv("PLATFORM_CONNECTORS_PATH", str(connectors))
    monkeypatch.setenv("PLATFORM_QUALITY_RULES_PATH", str(rules))
    (tmp_path / "inputs").mkdir(parents=True, exist_ok=True)
    return {"connectors": connectors, "pipelines": pipelines, "rules": rules}


class _FakeAudit:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    async def record(self, **kwargs) -> None:
        self.rows.append(kwargs)


def _service(tmp_path: Path, *, http_transport=None, with_quality: bool = True):
    audit = _FakeAudit()
    volumes = VolumeStore(tmp_path / "data" / "volumes")
    quality = None
    if with_quality:
        quality = QualityService(
            event_store=None,
            payload_store=None,
            audit=audit,
            rule_store=QualityRuleStore(tmp_path / "quality_rules.yaml"),
            store=QualityStore(tmp_path / "data" / "quality.db"),
        )
    service = PipelineService(
        audit=audit,
        quality=quality,
        volume_store=volumes,
        http_transport=http_transport,
        input_root=tmp_path / "inputs",
        bundle_dir=tmp_path / "data" / "bundles",
    )
    return service, audit, volumes, quality


def test_default_config_validates_and_invalid_fail_closed(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    document = PipelineStore().load_document()
    assert len(document.pipelines) == 2
    layers = document.pipelines[0].layers
    assert [layer.layer.value for layer in layers] == [
        "ods",
        "dwd",
        "dim",
        "dws",
        "ads",
    ]
    assert layers[3].source_layer == "dwd_orders"
    assert layers[4].operations[0].op == "join"
    assert cron_matches("0 2 * * *", datetime(2026, 12, 15, 2, 0, tzinfo=UTC))
    assert not cron_matches("0 2 * * *", datetime(2026, 12, 15, 3, 0, tzinfo=UTC))
    assert next_run_after("0 2 * * *", datetime(2026, 12, 15, 2, 30, tzinfo=UTC)) == datetime(
        2026, 12, 16, 2, 0, tzinfo=UTC
    )
    with pytest.raises(ValueError):
        parse_cron("invalid cron")
    with pytest.raises(ValueError):
        parse_cron("* * *")

    with pytest.raises(ContractViolationError):
        PipelineStore(tmp_path / "missing.yaml").load_document()
    with pytest.raises(ContractViolationError):
        from core.pipeline.stores import ConnectorStore

        ConnectorStore(tmp_path / "missing-connectors.yaml").load_document()

    base_pipeline = {
        "pipeline_id": "p-bad",
        "name": "bad",
        "source_connector": "connector-orders-volume",
        "layers": [{"layer_id": "ods", "layer": "ods"}],
    }
    bad_cases = [
        {**base_pipeline, "layer": "wdw"},
        {
            **base_pipeline,
            "pipeline_id": "p1",
            "depends_on": ["p2"],
        },
        {
            **base_pipeline,
            "layers": [{"layer_id": "dwd", "layer": "dwd"}],
        },
        {
            **base_pipeline,
            "layers": [
                {"layer_id": "ods", "layer": "ods"},
                {"layer_id": "x", "layer": "dwd", "source_layer": "missing"},
            ],
        },
        {**base_pipeline, "layers": [{"layer_id": "ods", "layer": "ods", "source_layer": "x"}]},
        {
            **base_pipeline,
            "layers": [
                {"layer_id": "ods", "layer": "ods"},
                {"layer_id": "dw", "layer": "dwd", "operations": [{"op": "join", "right_layer": "x", "left_on": ["a"], "right_on": ["a"]}]},
            ],
        },
        {
            **base_pipeline,
            "layers": [
                {
                    "layer_id": "ods",
                    "layer": "ods",
                    "expectations": [{"expectation_id": "e1", "type": "range", "column": "a", "params": {}}],
                }
            ],
        },
        {**base_pipeline, "schedule": {"cron": "bad"}},
        {**base_pipeline, "depends_on": ["p-bad"]},
    ]
    for case in bad_cases:
        with pytest.raises(Exception):
            PipelineDocument.model_validate({"version": "1.0.0", "pipelines": [case]})

    with pytest.raises(Exception):
        ConnectorDefinition.model_validate(
            {
                "connector_id": "c-secret",
                "name": "secret",
                "type": "http",
                "config": {"url": "https://example.com", "password": "inline"},
            }
        )
    with pytest.raises(Exception):
        ConnectorDefinition.model_validate(
            {
                "connector_id": "c-bad",
                "name": "bad",
                "type": "http",
                "config": {"url": "ftp://example.com"},
            }
        )

    cycle_document = {
        "version": "1.0.0",
        "pipelines": [
            {**base_pipeline, "pipeline_id": "a", "depends_on": ["b"]},
            {**base_pipeline, "pipeline_id": "b", "depends_on": ["a"]},
        ],
    }
    with pytest.raises(Exception):
        PipelineDocument.model_validate(cycle_document)


def test_engine_transforms_and_expectations(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    definition = PipelineStore().get_pipeline("pipeline-sales-orders")
    assert definition is not None
    outcome = execute_pipeline(
        definition,
        _records(),
        logical_date=datetime(2026, 12, 15, tzinfo=UTC),
        executed_at=datetime(2026, 12, 15, tzinfo=UTC),
    )
    by_layer = {layer.layer_id: layer for layer in outcome.layers}
    assert by_layer["ods_orders"].output_rows == 4
    # cancelled 单被过滤，重复订单号按 updated_at 保留最后一条
    dwd_rows = by_layer["dwd_orders"].rows
    assert len(dwd_rows) == 2
    north = next(row for row in dwd_rows if row["region"] == "north")
    assert north["amount"] == 120.0
    assert north["amount_with_tax"] == pytest.approx(135.6)
    assert north["normalized_status"] == "paid"
    assert north["_ingested_at"] == "2026-12-15T00:00:00+00:00"
    assert {row["region"] for row in by_layer["dim_region"].rows} == {"north", "east"}
    dim_north = next(row for row in by_layer["dim_region"].rows if row["region"] == "north")
    assert dim_north["region_group"] == "北部"
    aggregates = {row["region"]: row for row in by_layer["dws_region_sales"].rows}
    assert aggregates["north"]["order_count"] == 1
    assert aggregates["north"]["total_amount"] == 120.0
    ads = {row["region"]: row for row in by_layer["ads_region_sales"].rows}
    assert ads["east"]["region_group"] == "东部"
    assert ads["east"]["order_count"] == 1
    assert all(item.status == "passed" for item in outcome.expectations)

    rows = [
        {"id": 1, "value": 5, "code": "AB-1", "status": "open", "ts": "2026-12-15T00:00:00Z"},
        {"id": 2, "value": 150, "code": "bad", "status": "closed", "ts": "2026-12-14T00:00:00Z"},
        {"id": 3, "value": None, "code": "AB-2", "status": "open", "ts": "not-a-time"},
    ]
    reference = datetime(2026, 12, 15, 1, 0, tzinfo=UTC)
    result = evaluate_expectation(
        Expectation(expectation_id="e-null", type="not_null", column="value", params={"max_null_count": 1}),
        "l",
        rows,
        reference_time=reference,
        fallback_time=reference,
    )
    assert result.status == "passed" and result.observed["null_count"] == 1
    result = evaluate_expectation(
        Expectation(expectation_id="e-unique", type="unique", columns=["id"]),
        "l",
        rows,
        reference_time=reference,
        fallback_time=reference,
    )
    assert result.status == "passed"
    result = evaluate_expectation(
        Expectation(
            expectation_id="e-range",
            type="range",
            column="value",
            params={"min": 0, "max": 100, "max_violations": 1},
        ),
        "l",
        rows,
        reference_time=reference,
        fallback_time=reference,
    )
    assert result.status == "failed" and result.observed["violations"] == 2
    result = evaluate_expectation(
        Expectation(
            expectation_id="e-regex",
            type="regex",
            column="code",
            params={"pattern": r"^AB-\d+$", "max_violations": 0},
        ),
        "l",
        rows,
        reference_time=reference,
        fallback_time=reference,
    )
    assert result.status == "failed" and result.observed["violations"] == 1
    result = evaluate_expectation(
        Expectation(
            expectation_id="e-accepted",
            type="accepted_values",
            column="status",
            params={"values": ["open", "closed"], "max_violations": 0},
        ),
        "l",
        rows,
        reference_time=reference,
        fallback_time=reference,
    )
    assert result.status == "passed"
    result = evaluate_expectation(
        Expectation(expectation_id="e-rows", type="row_count", params={"min": 4}),
        "l",
        rows,
        reference_time=reference,
        fallback_time=reference,
    )
    assert result.status == "failed" and result.observed["row_count"] == 3
    result = evaluate_expectation(
        Expectation(
            expectation_id="e-fresh",
            type="freshness",
            column="ts",
            params={"max_age_minutes": 30},
        ),
        "l",
        rows,
        reference_time=reference,
        fallback_time=reference,
    )
    assert result.status == "failed" and result.observed["parse_errors"] == 1


async def test_connectors_volume_file_http_and_path_safety(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    volumes = VolumeStore(tmp_path / "data" / "volumes")
    _write_volume(volumes, _records())
    connector_store = PipelineStore().list_pipelines()
    assert connector_store
    from core.pipeline.stores import ConnectorStore

    connectors = ConnectorStore()
    volume_connector = connectors.get_connector("connector-orders-volume")
    assert volume_connector is not None
    records = await fetch_connector_records(
        volume_connector,
        tenant="acme",
        volume_store=volumes,
        input_root=tmp_path / "inputs",
    )
    assert len(records) == 4 and records[0]["order_id"] == "o1"

    (tmp_path / "inputs" / "orders.json").write_text(
        json.dumps({"records": _records()[:2]}), encoding="utf-8"
    )
    file_connector = ConnectorDefinition(
        connector_id="c-file",
        name="local file",
        type="file",
        config={"path": "orders.json"},
    )
    file_records = await fetch_connector_records(
        file_connector,
        tenant="acme",
        volume_store=volumes,
        input_root=tmp_path / "inputs",
    )
    assert len(file_records) == 2
    escape = file_connector.model_copy(update={"config": {"path": "../outside.json"}})
    with pytest.raises(PlatformError) as exc:
        await fetch_connector_records(
            escape, tenant="acme", volume_store=volumes, input_root=tmp_path / "inputs"
        )
    assert exc.value.code == "CONNECTOR_FETCH_FAILED"

    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(200, json={"data": {"items": _records()[:1]}})

    monkeypatch.setenv("TEST_CONNECTOR_TOKEN", "token-value")
    http_connector = ConnectorDefinition(
        connector_id="c-http",
        name="http",
        type="http",
        config={
            "url": "https://api.example.com/orders",
            "records_path": "data.items",
            "token_env": "TEST_CONNECTOR_TOKEN",
        },
    )
    transport = httpx.MockTransport(handler)
    fetched = await fetch_connector_records(
        http_connector,
        tenant="acme",
        volume_store=volumes,
        input_root=tmp_path / "inputs",
        http_transport=transport,
    )
    assert len(fetched) == 1
    assert seen_headers.get("authorization") == "Bearer token-value"

    failing = httpx.MockTransport(lambda request: httpx.Response(503, json={}))
    with pytest.raises(PlatformError) as exc:
        await fetch_connector_records(
            http_connector,
            tenant="acme",
            volume_store=volumes,
            input_root=tmp_path / "inputs",
            http_transport=failing,
        )
    assert exc.value.code == "CONNECTOR_FETCH_FAILED"


async def test_pipeline_run_layers_idempotency_and_version(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    service, audit, volumes, _ = _service(tmp_path)
    _write_volume(volumes, _records())
    run = await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="admin")
    assert run.status == RunStatus.SUCCEEDED
    assert run.tables == {
        "ods_orders": 4,
        "dwd_orders": 2,
        "dim_region": 2,
        "dws_region_sales": 2,
        "ads_region_sales": 2,
    }
    tables = {table.layer_id: table for table in service.list_tables("acme")}
    assert tables["ods_orders"].layer.value == "ods"
    ads = service.get_table("acme", "pipeline-sales-orders", "ads_region_sales")
    assert {row["region"] for row in ads["rows"]} == {"north", "east"}
    assert ads["rows"][0]["region_group"]

    logical = datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
    first = await service.run_pipeline(
        "pipeline-sales-orders", tenant="acme", actor="admin", logical_date=logical
    )
    second = await service.run_pipeline(
        "pipeline-sales-orders", tenant="acme", actor="admin", logical_date=logical
    )
    assert first.run_id == second.run_id
    assert first.status == RunStatus.SUCCEEDED
    assert len([item for item in service.list_runs("acme") if item.logical_date]) == 1

    pipeline = service.get_pipeline_definition("pipeline-sales-orders")
    updated = await service.upsert_pipeline(
        pipeline.model_copy(update={"name": "销售订单分层管线 v2"}),
        tenant="acme",
        actor="admin",
    )
    assert updated.version == pipeline.version + 1
    tools = [row["tool"] for row in audit.rows]
    assert "pipeline_upsert" in tools and "pipeline_run" in tools


async def test_failed_expectations_block_materialization_and_alert(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    service, audit, volumes, quality = _service(tmp_path)
    _write_volume(volumes, _records())
    good = await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="admin")
    assert good.status == RunStatus.SUCCEEDED
    runs_before = service.get_table("acme", "pipeline-sales-orders", "ods_orders")["table"]["run_id"]

    dirty = [{"region": "north", "amount": 10.0}]
    _write_volume(volumes, dirty)
    bad = await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="admin")
    assert bad.status == RunStatus.FAILED
    assert bad.error and "ods-order-id-not-null" in bad.error
    assert bad.alert_ids
    assert bad.summary["materialized"] is False
    # 失败运行不覆盖已物化表
    current = service.get_table("acme", "pipeline-sales-orders", "ods_orders")
    assert current["table"]["run_id"] == runs_before
    assert len(current["rows"]) == 4

    alerts = quality.list_alerts("acme", status="open")
    assert len(alerts) == len(bad.alert_ids)
    assert all(alert.kind.value == "expectation" for alert in alerts)
    assert all(alert.run_id == bad.run_id for alert in alerts)
    assert any(row["tool"] == "pipeline_run" and row["decision"] == "deny" for row in audit.rows)

    # warn 级别失败：运行成功并写入告警
    pipelines_path = tmp_path / "pipelines.yaml"
    store = PipelineStore(pipelines_path)
    pipeline = store.get_pipeline("pipeline-sales-orders")
    assert pipeline is not None
    warn_layers = []
    for layer in pipeline.layers:
        if layer.layer_id == "dwd_orders":
            expectations = [
                item.model_copy(update={"severity": ExpectationSeverity.WARN})
                for item in layer.expectations
            ]
            layer = layer.model_copy(update={"expectations": expectations})
        warn_layers.append(layer)
    store.upsert_pipeline(pipeline.model_copy(update={"layers": warn_layers}), actor="admin")
    _write_volume(
        volumes,
        [_records()[0], {**_records()[3], "region": "unknown"}],
    )
    warned = await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="admin")
    assert warned.status == RunStatus.SUCCEEDED
    assert warned.warnings
    assert warned.alert_ids
    assert warned.summary["failed_expectations"] >= 1
    alerts_after = quality.list_alerts("acme", status="open")
    assert len(alerts_after) > len(alerts)
    assert any(alert.kind.value == "expectation" for alert in alerts_after)


async def test_dag_ordering_skip_on_failure_and_delete_guards(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    service, audit, volumes, _ = _service(tmp_path)
    _write_volume(volumes, _records())
    dag = await service.run_dag(
        tenant="acme", actor="admin", pipeline_ids=["pipeline-orders-anomaly-ads"]
    )
    assert dag.status == RunStatus.SUCCEEDED
    assert [step.pipeline_id for step in dag.steps] == [
        "pipeline-sales-orders",
        "pipeline-orders-anomaly-ads",
    ]
    assert all(step.status == RunStatus.SUCCEEDED for step in dag.steps)
    tables = {table.layer_id for table in service.list_tables("acme") if table.pipeline_id == "pipeline-orders-anomaly-ads"}
    assert "ads_anomaly_orders" in tables
    anomaly_rows = service.get_table(
        "acme", "pipeline-orders-anomaly-ads", "ads_anomaly_orders"
    )["rows"]
    assert {row["order_id"] for row in anomaly_rows} == {"o2", "o3"}

    # 上游失败 -> 下游 skipped
    _write_volume(volumes, [{"region": "north", "amount": 1.0}])
    failed_dag = await service.run_dag(
        tenant="acme", actor="admin", pipeline_ids=["pipeline-orders-anomaly-ads", "pipeline-sales-orders"][:1]
    )
    assert failed_dag.status == RunStatus.FAILED
    assert [step.status for step in failed_dag.steps] == [
        RunStatus.FAILED,
        RunStatus.SKIPPED,
    ]
    assert failed_dag.steps[1].blocked_by == ["pipeline-sales-orders"]

    # 被依赖的管线禁止删除；被管线引用的连接器禁止删除
    with pytest.raises(PlatformError) as exc:
        await service.delete_pipeline("pipeline-sales-orders", tenant="acme", actor="admin")
    assert exc.value.code == "PIPELINE_IN_USE"
    with pytest.raises(PlatformError) as exc:
        await service.delete_connector("connector-orders-volume", tenant="acme", actor="admin")
    assert exc.value.code == "CONNECTOR_IN_USE"
    with pytest.raises(PlatformError) as exc:
        await service.run_pipeline("pipeline-missing", tenant="acme", actor="admin")
    assert exc.value.code == "PIPELINE_NOT_FOUND"
    tools = [row["tool"] for row in audit.rows]
    assert "pipeline_dag_run" in tools


async def test_scheduler_tick_and_status(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    service, _, volumes, _ = _service(tmp_path)
    _write_volume(volumes, _records())
    status = service.scheduler_status("acme", now=datetime(2026, 12, 15, 1, 0, tzinfo=UTC))
    assert len(status["schedules"]) == 1
    assert status["schedules"][0]["next_run_at"] == "2026-12-15T02:00:00+00:00"

    not_due = await service.scheduler_tick(
        tenant="acme", actor="admin", now=datetime(2026, 12, 15, 1, 59, tzinfo=UTC)
    )
    assert not_due["due"] == []
    assert not_due["dag_run"] is None

    due = await service.scheduler_tick(
        tenant="acme", actor="admin", now=datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
    )
    assert due["due"] == ["pipeline-sales-orders"]
    assert due["dag_run"]["status"] == "succeeded"
    assert due["executed"] == 1
    slot_run_id = due["dag_run"]["steps"][0]["run_id"]

    repeat = await service.scheduler_tick(
        tenant="acme", actor="admin", now=datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
    )
    assert repeat["due"] == []
    assert repeat["dag_run"] is None
    assert service.get_run("acme", slot_run_id).status == RunStatus.SUCCEEDED

    next_day = await service.scheduler_tick(
        tenant="acme", actor="admin", now=datetime(2026, 12, 16, 2, 0, tzinfo=UTC)
    )
    assert next_day["due"] == ["pipeline-sales-orders"]
    status_after = service.scheduler_status(
        "acme", now=datetime(2026, 12, 16, 2, 1, tzinfo=UTC)
    )
    assert status_after["schedules"][0]["last_slot"] == "2026-12-16T02:00:00+00:00"


async def test_bundle_export_verify_tamper_and_cli(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    service, _, _, _ = _service(tmp_path)
    bundle = await service.create_bundle(
        tenant="acme", actor="admin", label="release-1", version="2.0.0"
    )
    assert bundle.manifest.artifact_counts == {
        "connectors": 2,
        "pipelines": 2,
        "quality_rules": 6,
    }
    assert len(bundle.manifest.checksum) == 64
    bundle_file = tmp_path / "data" / "bundles" / f"{bundle.bundle_id}.json"
    assert bundle_file.exists()
    cli_result = verify_bundle_file(bundle_file)
    assert cli_result["valid"] is True
    assert cli_result["expected_checksum"] == bundle.manifest.checksum

    verified = await service.verify_bundle(bundle.bundle_id, tenant="acme", actor="admin")
    assert verified["valid"] is True
    assert verified["file_path"] == str(bundle_file)

    tampered = bundle.model_dump(mode="json")
    tampered["content"]["pipelines"]["pipelines"][0]["name"] = "tampered"
    tampered_file = tmp_path / "tampered.json"
    tampered_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    tampered_result = verify_bundle_file(tampered_file)
    assert tampered_result["valid"] is False
    assert any("checksum" in issue for issue in tampered_result["issues"])

    from core.pipeline.bundle import main as bundle_cli_main

    assert bundle_cli_main(["verify", str(bundle_file)]) == 0
    assert bundle_cli_main(["verify", str(tampered_file)]) == 1

    listed = service.list_bundles("acme")
    assert len(listed) == 1
    stored = service.get_bundle("acme", bundle.bundle_id)
    assert stored.manifest.checksum == bundle.manifest.checksum


async def test_tenant_isolation_for_tables_runs_and_bundles(tmp_path: Path, monkeypatch):
    _env_files(tmp_path, monkeypatch)
    service, _, volumes, _ = _service(tmp_path)
    _write_volume(volumes, _records(), tenant="acme")
    await service.run_pipeline("pipeline-sales-orders", tenant="acme", actor="admin")
    await service.create_bundle(tenant="acme", actor="admin")
    assert service.list_tables("beta") == []
    assert service.list_runs("beta") == []
    assert service.list_bundles("beta") == []
    with pytest.raises(PlatformError) as exc:
        service.get_table("beta", "pipeline-sales-orders", "ads_region_sales")
    assert exc.value.code == "TABLE_NOT_FOUND"
    run = service.list_runs("acme")[0]
    with pytest.raises(PlatformError) as exc:
        service.get_run("beta", run.run_id)
    assert exc.value.code == "RUN_NOT_FOUND"
    beta_volume = await service.run_pipeline(
        "pipeline-sales-orders", tenant="beta", actor="admin"
    )
    assert beta_volume.status == RunStatus.FAILED
    assert beta_volume.tenant == "beta"


async def test_pipeline_admin_api_end_to_end(tmp_path: Path, monkeypatch):
    files = _env_files(tmp_path, monkeypatch)
    gateway = await bootstrap_gateway()
    try:
        client = TestClient(create_admin_app(gateway))
        admin = {"X-Auth-Token": "token-admin"}
        beta = {"X-Auth-Token": "token-beta"}
        analyst = {"X-Auth-Token": "token-sales-read"}
        volumes = client.app.state.volume_store
        _write_volume(volumes, _records())

        assert client.get("/api/v1/pipelines", headers=analyst).status_code == 403
        assert client.get("/api/v1/pipelines", headers=beta).status_code == 403
        assert client.get("/api/v1/pipelines", headers=admin).status_code == 200
        status = client.get("/api/v1/pipelines/status", headers=admin)
        assert status.status_code == 200
        assert status.json()["pipelines"] == 2

        connectors = client.get("/api/v1/connectors", headers=admin)
        assert connectors.status_code == 200
        assert len(connectors.json()["connectors"]) == 2
        tested = client.post("/api/v1/connectors/connector-orders-volume/test", headers=admin)
        assert tested.status_code == 200
        assert tested.json()["record_count"] == 4
        assert "order_id" in tested.json()["fields"]

        created_connector = client.post(
            "/api/v1/connectors",
            json={
                "connector_id": "connector-api-test",
                "name": "API 测试连接器",
                "type": "volume",
                "config": {"volume": "sales/business/orders", "path": "orders.jsonl"},
            },
            headers=admin,
        )
        assert created_connector.status_code == 201
        updated_connector = client.put(
            "/api/v1/connectors/connector-api-test",
            json={
                "name": "API 测试连接器 v2",
                "type": "volume",
                "config": {"volume": "sales/business/orders", "path": "orders.jsonl"},
            },
            headers=admin,
        )
        assert updated_connector.status_code == 200
        assert updated_connector.json()["revision"] == 2

        # 新建管线并执行
        pipeline_payload = {
            "pipeline_id": "pipeline-api-mini",
            "name": "API 迷你管线",
            "source_connector": "connector-api-test",
            "layers": [
                {
                    "layer_id": "ods_orders",
                    "layer": "ods",
                    "expectations": [
                        {
                            "expectation_id": "api-not-null",
                            "type": "not_null",
                            "column": "order_id",
                        }
                    ],
                },
                {
                    "layer_id": "ads_orders",
                    "layer": "ads",
                    "source_layer": "ods_orders",
                    "operations": [
                        {"op": "select", "fields": ["order_id", "amount"]},
                        {"op": "filter", "conditions": [{"field": "amount", "operator": "gt", "value": 60}]},
                    ],
                },
            ],
        }
        assert client.post("/api/v1/pipelines", json=pipeline_payload, headers=analyst).status_code == 403
        created = client.post("/api/v1/pipelines", json=pipeline_payload, headers=admin)
        assert created.status_code == 201
        assert created.json()["version"] == 1
        updated = client.put(
            "/api/v1/pipelines/pipeline-api-mini",
            json={**pipeline_payload, "name": "API 迷你管线 v2"},
            headers=admin,
        )
        assert updated.status_code == 200 and updated.json()["version"] == 2

        run_response = client.post("/api/v1/pipelines/pipeline-api-mini/run", json={}, headers=admin)
        assert run_response.status_code == 200
        run_body = run_response.json()
        assert run_body["status"] == "succeeded"
        assert run_body["tables"]["ads_orders"] == 3
        assert client.get("/api/v1/pipelines/runs", headers=admin).status_code == 200
        assert client.get(f"/api/v1/pipelines/runs/{run_body['run_id']}", headers=admin).status_code == 200

        tables = client.get("/api/v1/pipelines/tables", headers=admin)
        assert tables.status_code == 200
        table = client.get(
            "/api/v1/pipelines/tables/pipeline-api-mini/ads_orders", headers=admin
        )
        assert table.status_code == 200
        assert len(table.json()["rows"]) == 3
        assert client.get(
            "/api/v1/pipelines/tables/pipeline-api-mini/ads_orders", headers=beta
        ).status_code == 403
        assert client.get(
            "/api/v1/pipelines/tables/pipeline-api-mini/missing", headers=admin
        ).status_code == 404

        dag_response = client.post(
            "/api/v1/pipelines/dag/run",
            json={"pipeline_ids": ["pipeline-api-mini"]},
            headers=admin,
        )
        assert dag_response.status_code == 200
        assert dag_response.json()["status"] == "succeeded"
        assert client.get("/api/v1/pipelines/dag/runs", headers=admin).status_code == 200

        tick = client.post(
            "/api/v1/pipelines/scheduler/tick",
            json={"now": "2026-12-15T02:00:00Z"},
            headers=admin,
        )
        assert tick.status_code == 200
        assert tick.json()["due"] == ["pipeline-sales-orders"]
        schedule_status = client.get("/api/v1/pipelines/scheduler/status", headers=admin)
        assert schedule_status.status_code == 200
        assert schedule_status.json()["schedules"][0]["pipeline_id"] == "pipeline-sales-orders"

        bundle_response = client.post(
            "/api/v1/pipelines/bundles",
            json={"label": "api-release", "version": "1.0.0"},
            headers=admin,
        )
        assert bundle_response.status_code == 201
        bundle_id = bundle_response.json()["bundle_id"]
        assert client.get("/api/v1/pipelines/bundles", headers=admin).status_code == 200
        assert client.get(f"/api/v1/pipelines/bundles/{bundle_id}", headers=admin).status_code == 200
        verified = client.post(
            f"/api/v1/pipelines/bundles/{bundle_id}/verify", headers=admin
        )
        assert verified.status_code == 200 and verified.json()["valid"] is True

        # 被使用中的连接器/管线删除冲突 409
        assert client.delete("/api/v1/connectors/connector-api-test", headers=admin).status_code == 409
        assert client.delete("/api/v1/pipelines/pipeline-sales-orders", headers=admin).status_code == 409
        assert client.get("/api/v1/pipelines/pipeline-missing", headers=admin).status_code == 404

        # 非法载荷 400
        assert client.post("/api/v1/pipelines", json={"pipeline_id": "x"}, headers=admin).status_code == 400
        assert client.post("/api/v1/connectors", json={"connector_id": "x"}, headers=admin).status_code == 400

        # 审计记录覆盖写操作
        audit_response = client.get("/api/v1/audit", headers=admin)
        assert audit_response.status_code == 200
        tools_used = {row.get("tool") for row in audit_response.json()}
        assert {"pipeline_upsert", "pipeline_run", "pipeline_dag_run", "connector_test", "bundle_create", "bundle_verify"} <= tools_used
        assert "pipeline_scheduler_tick" in tools_used
    finally:
        await gateway.service._audit.close()
