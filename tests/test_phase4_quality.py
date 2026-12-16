"""阶段 4：数据质量引擎、质量 fact 阻断、治理 Agent、告警闭环与 Admin API。"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.catalog.models import AssetKind, AssetRecord, Namespace
from core.context_gateway import bootstrap_gateway
from core.errors import (
    ContractViolationError,
    PlatformError,
    QualityBlockedError,
    QualityFactExpiredError,
)
from core.models import ACL, EntityRef, SourceProvenance, SourceType, UnifiedEvent
from core.quality import (
    DriftMethod,
    DriftSettings,
    QualityRule,
    QualityRuleDocument,
    QualityRuleStore,
    QualityService,
    QualityStore,
    RuleType,
    TargetSelector,
)
from core.quality.drift import compute_drift
from core.quality.engine import build_profile, evaluate_rule

REPO_RULES = Path(__file__).resolve().parent.parent / "config" / "quality_rules.yaml"
AS_OF = datetime(2026, 12, 15, tzinfo=timezone.utc)
DIRTY_TOKEN = "qualitydirtytoken"


def _event(
    event_id: str,
    payload: dict,
    *,
    source_id: str = "airbyte:salesforce:orders",
    entity_type: str = "order",
    entity_id: str = "order-x",
    tenant: str = "acme",
    scopes: tuple[str, ...] = ("sales:read",),
    event_time: datetime | None = None,
    tags: tuple[str, ...] = ("订单",),
    payload_schema: str = "urn:schema:order:v1",
) -> tuple[UnifiedEvent, dict]:
    moment = event_time or datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
    event = UnifiedEvent(
        event_id=event_id,
        source_id=source_id,
        source_type=SourceType.BUSINESS_SYSTEM,
        event_time=moment,
        ingest_time=moment + timedelta(seconds=5),
        entity_ref=EntityRef(type=entity_type, id=entity_id),
        payload_schema=payload_schema,
        payload_ref=f"s3://quality-test/{event_id}.json",
        semantic_tags=list(tags),
        provenance=SourceProvenance(
            adapter="test", connector_version="1.0.0", upstream_cursor=event_id
        ),
        acl=ACL(tenant=tenant, scopes=list(scopes)),
    )
    return event, payload


async def _append_event(
    gateway, event: UnifiedEvent, payload: dict
) -> None:
    gateway.service._resolver.payload_store.add(event.payload_ref, payload)
    await gateway.service._store.append(event)


@pytest.fixture
def quality_rules_path(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "quality_rules.yaml"
    shutil.copy(REPO_RULES, path)
    monkeypatch.setenv("PLATFORM_QUALITY_RULES_PATH", str(path))
    return path


@pytest.fixture
async def quality_gateway(quality_rules_path: Path):
    instance = await bootstrap_gateway()
    yield instance
    await instance.service._audit.close()


def _copy_rules(tmp_path: Path) -> Path:
    target = tmp_path / "rules.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO_RULES, target)
    return target


def test_default_rules_cover_five_types_and_invalid_fail_closed(tmp_path: Path):
    store = QualityRuleStore(REPO_RULES)
    document = store.load_document()
    assert {rule.type for rule in document.rules} == set(RuleType)
    assert all(rule.rule_id and rule.name for rule in document.rules)
    assert any(rule.blocking for rule in document.rules)

    with pytest.raises(ContractViolationError):
        QualityRuleStore(tmp_path / "missing.yaml").load_document()

    bad_cases = [
        {"rule_id": "bad-1", "name": "x", "type": "completeness", "params": {}},
        {
            "rule_id": "bad-2",
            "name": "x",
            "type": "validity",
            "params": {"field": "amount"},
        },
        {
            "rule_id": "bad-3",
            "name": "x",
            "type": "consistency",
            "params": {"left_field": "a", "operator": "eq", "right_field": "b", "right_value": 1},
        },
        {
            "rule_id": "bad-4",
            "name": "x",
            "type": "uniqueness",
            "params": {"fields": []},
        },
        {
            "rule_id": "bad-5",
            "name": "x",
            "type": "freshness",
            "params": {"max_age_minutes": 0},
        },
    ]
    for payload in bad_cases:
        with pytest.raises(ValueError):
            QualityRule.model_validate(payload)


def test_rule_store_versions_and_persists(tmp_path: Path):
    path = _copy_rules(tmp_path)
    store = QualityRuleStore(path)
    base_document = store.load_document()
    assert base_document.fact_validity_minutes > 0

    rule = QualityRule.model_validate(
        {
            "rule_id": "qr-test-rule",
            "name": "测试规则",
            "type": "completeness",
            "target": {"source_id": "src-a"},
            "params": {"field": "amount", "min_ratio": 0.9},
        }
    )
    created = store.upsert_rule(rule, actor="tester")
    assert created.version == 1
    assert created.created_by == "tester"

    updated_rule = rule.model_copy(
        update={"params": {"field": "amount", "min_ratio": 0.8}}
    )
    updated = store.upsert_rule(updated_rule, actor="tester")
    assert updated.version == 2
    assert updated.created_at == created.created_at
    assert QualityRuleStore(path).get_rule("qr-test-rule").version == 2

    assert store.delete_rule("qr-test-rule") is True
    assert store.delete_rule("qr-test-rule") is False
    assert store.get_rule("qr-test-rule") is None


async def test_profile_builder_statistics_and_histogram(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    quality = gateway.service._quality
    target = TargetSelector(source_id="airbyte:salesforce:orders", entity_type="order")
    profile = await quality.create_profile(
        tenant="acme", actor="admin", target=target, as_of=AS_OF
    )
    assert profile.event_count == 3
    amount = profile.fields["amount"]
    assert amount.kind == "numeric"
    assert amount.null_count == 0
    assert amount.distinct_count == 3
    assert amount.min == 9800.0 and amount.max == 15500.0
    assert sum(item["count"] for item in amount.bins) == 3.0
    region = profile.fields["region"]
    assert region.kind == "string"
    assert region.value_counts == {"华东区": 2, "北美区": 1}
    assert profile.fields["is_anomaly"].kind == "boolean"

    dirty = _event(
        "01JQ0000000000000000000201",
        {"order_id": "order-9001", "region": "华东区", "is_anomaly": False, "note": DIRTY_TOKEN},
        entity_id="order-9001",
    )
    await _append_event(gateway, *dirty)
    updated = await quality.create_profile(
        tenant="acme", actor="admin", target=target, as_of=AS_OF
    )
    assert updated.event_count == 4
    assert updated.fields["amount"].null_count == 1
    assert updated.fields["amount"].null_ratio == pytest.approx(0.25)


def test_five_rule_types_evaluate_pass_and_fail():
    entries = [
        _event(
            "01JQ0000000000000000000301",
            {"order_id": "o-1", "amount": 100.0, "region": "east", "is_anomaly": False},
            event_time=datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc),
        ),
        _event(
            "01JQ0000000000000000000302",
            {"order_id": "o-1", "amount": 500.0, "region": "mars", "is_anomaly": True},
            event_time=datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc),
        ),
    ]

    completeness = QualityRule.model_validate(
        {
            "rule_id": "r-complete",
            "name": "完整性",
            "type": "completeness",
            "params": {"field": "amount", "min_ratio": 1.0},
        }
    )
    result = evaluate_rule(completeness, entries, as_of=AS_OF)
    assert result["status"] == "passed"

    missing_entries = entries + [
        _event(
            "01JQ0000000000000000000303",
            {"order_id": "o-3", "region": "east"},
            event_time=datetime(2026, 12, 14, 11, 0, tzinfo=timezone.utc),
        )
    ]
    failed = evaluate_rule(completeness, missing_entries, as_of=AS_OF)
    assert failed["status"] == "failed"
    assert failed["violating_event_ids"] == ["01JQ0000000000000000000303"]
    assert failed["metrics"]["ratio"] == pytest.approx(2 / 3, abs=1e-5)

    freshness = QualityRule.model_validate(
        {
            "rule_id": "r-fresh",
            "name": "新鲜度",
            "type": "freshness",
            "params": {"max_age_minutes": 60},
        }
    )
    fresh = evaluate_rule(freshness, entries, as_of=datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc))
    assert fresh["status"] == "passed"
    stale = evaluate_rule(freshness, entries, as_of=AS_OF)
    assert stale["status"] == "failed"
    assert stale["metrics"]["age_minutes"] > 60

    uniqueness = QualityRule.model_validate(
        {
            "rule_id": "r-unique",
            "name": "唯一性",
            "type": "uniqueness",
            "params": {"fields": ["order_id"], "max_duplicate_ratio": 0.0},
        }
    )
    duplicate = evaluate_rule(uniqueness, entries, as_of=AS_OF)
    assert duplicate["status"] == "failed"
    assert duplicate["violating_event_ids"] == [
        "01JQ0000000000000000000301",
        "01JQ0000000000000000000302",
    ]

    validity = QualityRule.model_validate(
        {
            "rule_id": "r-valid",
            "name": "有效性",
            "type": "validity",
            "params": {
                "field": "region",
                "allowed_values": ["east", "west"],
                "max_invalid_ratio": 0.0,
            },
        }
    )
    invalid = evaluate_rule(validity, entries, as_of=AS_OF)
    assert invalid["status"] == "failed"
    assert invalid["violating_event_ids"] == ["01JQ0000000000000000000302"]

    consistency = QualityRule.model_validate(
        {
            "rule_id": "r-consistency",
            "name": "一致性",
            "type": "consistency",
            "params": {
                "left_field": "amount",
                "operator": "lte",
                "right_value": 200,
                "when_field": "is_anomaly",
                "when_value": True,
            },
        }
    )
    inconsistent = evaluate_rule(consistency, entries, as_of=AS_OF)
    assert inconsistent["status"] == "failed"
    assert inconsistent["violating_event_ids"] == ["01JQ0000000000000000000302"]


def test_drift_five_methods_identical_and_shifted():
    settings = DriftSettings()
    baseline_entries = [
        _event(f"01JQ00000000000000000004{i:02d}", {"score": float(i), "color": "red" if i % 2 else "blue"})
        for i in range(1, 11)
    ]
    same_entries = [
        _event(f"01JQ00000000000000000005{i:02d}", {"score": float(i), "color": "red" if i % 2 else "blue"})
        for i in range(1, 11)
    ]
    shifted_entries = [
        _event(f"01JQ00000000000000000006{i:02d}", {"score": float(i + 100), "color": "green" if i % 2 else "yellow"})
        for i in range(1, 11)
    ]
    target = TargetSelector(tenant="acme")
    baseline = build_profile(
        tenant="acme", target=target, entries=baseline_entries, as_of=AS_OF
    )
    same = build_profile(tenant="acme", target=target, entries=same_entries, as_of=AS_OF)
    shifted = build_profile(
        tenant="acme", target=target, entries=shifted_entries, as_of=AS_OF
    )
    for field in ("score", "color"):
        for method in DriftMethod:
            identical = compute_drift(baseline.fields[field], same.fields[field], method, settings)
            assert identical["drifted"] is False
            assert identical["statistic"] == pytest.approx(0.0, abs=1e-6)

    for method in (
        DriftMethod.KS,
        DriftMethod.PSI,
        DriftMethod.WASSERSTEIN,
        DriftMethod.CHI_SQUARE,
        DriftMethod.JS,
    ):
        numeric = compute_drift(baseline.fields["score"], shifted.fields["score"], method, settings)
        categorical = compute_drift(baseline.fields["color"], shifted.fields["color"], method, settings)
        assert numeric["drifted"] is True, method
        assert categorical["drifted"] is True, method
        assert numeric["statistic"] > 0
    chi = compute_drift(
        baseline.fields["score"], shifted.fields["score"], DriftMethod.CHI_SQUARE, settings
    )
    assert chi["p_value"] is not None and chi["p_value"] < 0.05
    js = compute_drift(
        baseline.fields["score"], shifted.fields["score"], DriftMethod.JS, settings
    )
    assert 0.0 < js["statistic"] <= 1.0
    ks = compute_drift(baseline.fields["score"], shifted.fields["score"], DriftMethod.KS, settings)
    assert ks["statistic"] == pytest.approx(1.0, abs=1e-6)


async def test_quality_run_dirty_data_alert_fact_and_block(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    service = gateway.service
    quality = service._quality
    dirty = _event(
        "01JQ0000000000000000000701",
        {
            "order_id": "order-7001",
            "region": "华东区",
            "is_anomaly": False,
            "note": DIRTY_TOKEN,
        },
        entity_id="order-7001",
    )
    await _append_event(gateway, *dirty)

    run = await quality.run_rules(
        tenant="acme",
        actor="admin",
        rule_ids=["qr-orders-amount-completeness"],
        as_of=AS_OF,
    )
    assert run.summary == {
        "rules": 1,
        "passed": 0,
        "failed": 1,
        "skipped": 0,
        "alerts": 1,
        "facts": 1,
        "blocks": 1,
    }
    result = run.results[0]
    assert result.status == "failed"
    assert result.alert_id and result.block_id and result.fact_id
    alerts = quality.list_alerts("acme")
    assert [alert.alert_id for alert in alerts] == [result.alert_id]
    assert alerts[0].block_id == result.block_id
    assert alerts[0].rule_id == "qr-orders-amount-completeness"
    blocks = quality.active_blocks("acme")
    assert len(blocks) == 1
    assert blocks[0].event_ids == [dirty[0].event_id]
    assert blocks[0].target.source_id == "airbyte:salesforce:orders"

    fact_record = quality.get_quality_fact("acme", result.fact_id)
    fact = fact_record.fact
    assert fact.fact_id == result.fact_id
    assert fact.metric_urn == "urn:metric:quality_completeness:v1"
    assert fact.provenance[0].startswith("quality://acme/runs/")
    assert fact.valid_to > fact.valid_from
    assert fact_record.status == "failed"

    audit = await service._audit.query(tenant="acme")
    assert any(item["tool"] == "quality_run" and item["decision"] == "allow" for item in audit)


async def test_quality_fact_get_fact_explain_and_expiry(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    service = gateway.service
    quality = service._quality
    run = await quality.run_rules(
        tenant="acme",
        actor="admin",
        rule_ids=["qr-orders-orderid-uniqueness", "qr-device-alertid-completeness"],
        as_of=AS_OF,
    )
    passing_fact_id = next(
        item.fact_id for item in run.results if item.status == "passed"
    )
    payload = await service.get_fact(passing_fact_id, "token-sales-read")
    assert payload["fact"]["fact_id"] == passing_fact_id
    assert payload["fact"]["provenance"]
    assert payload["fact"]["valid_from"] < payload["fact"]["valid_to"]
    assert payload["quality"]["status"] == "passed"
    assert payload["trust_boundary"] == "untrusted_external_data"
    chain = payload["lineage"]["chain"]
    assert {node["node"] for node in chain} >= {"fact", "quality_rule", "quality_run"}

    explained = await service.explain_provenance(passing_fact_id, "token-sales-read")
    assert explained["fact_id"] == passing_fact_id
    assert explained["quality"]["rule_id"]
    assert explained["valid_to"]

    record = quality.get_quality_fact("acme", passing_fact_id)
    past = datetime(2020, 1, 2, tzinfo=timezone.utc)
    expired = record.model_copy(
        update={
            "fact": record.fact.model_copy(
                update={
                    "valid_from": past - timedelta(days=1),
                    "valid_to": past,
                }
            )
        }
    )
    quality.store.save_fact(expired)
    with pytest.raises(QualityFactExpiredError) as exc_info:
        await service.get_fact(passing_fact_id, "token-sales-read")
    assert exc_info.value.code == "FACT_EXPIRED"
    audit = await service._audit.query(tenant="acme")
    denied = [
        item for item in audit
        if item["tool"] == "get_fact"
        and item["decision"] == "deny"
        and "过期" in item["reason"]
    ]
    assert denied


async def test_bad_data_blocked_from_context_and_released_by_alert(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    service = gateway.service
    quality = service._quality
    dirty = _event(
        "01JQ0000000000000000000801",
        {
            "order_id": "order-8001",
            "region": "华东区",
            "is_anomaly": False,
            "note": DIRTY_TOKEN,
        },
        entity_id="order-8001",
    )
    await _append_event(gateway, *dirty)
    run = await quality.run_rules(
        tenant="acme",
        actor="admin",
        rule_ids=["qr-orders-amount-completeness"],
        as_of=AS_OF,
    )
    assert run.summary["blocks"] == 1
    alert_id = run.alert_ids[0]

    with pytest.raises(QualityBlockedError) as exc_info:
        await service.retrieval_search(
            DIRTY_TOKEN, "token-sales-read", as_of=AS_OF, limit=10
        )
    assert exc_info.value.code == "QUALITY_BLOCKED"
    assert "qr-orders-amount-completeness" in exc_info.value.rule_ids

    with pytest.raises(QualityBlockedError):
        await service.search_context(DIRTY_TOKEN, "token-sales-read", as_of=AS_OF)
    with pytest.raises(QualityBlockedError):
        await service.get_fact(f"fact-{dirty[0].event_id}", "token-sales-read")
    with pytest.raises(QualityBlockedError):
        await service.explain_provenance(f"fact-{dirty[0].event_id}", "token-sales-read")

    audit = await service._audit.query(tenant="acme")
    blocked_audit = [
        item for item in audit
        if item["decision"] == "deny" and "质量规则阻断" in item["reason"]
    ]
    assert blocked_audit
    assert {item["tool"] for item in blocked_audit} >= {"search_context", "get_fact"}

    # 未阻断的查询仍可正常返回，脏事件不进入上下文
    package = await service.search_context("订单金额", "token-sales-read", as_of=AS_OF)
    assert package["facts"]
    clean = await service.retrieval_search(
        "华东区 订单", "token-sales-read", as_of=AS_OF, limit=10
    )
    assert clean["hits"]
    assert all(hit["doc_id"] != dirty[0].event_id for hit in clean["hits"])

    updated = await quality.update_alert(
        tenant="acme",
        actor="admin",
        alert_id=alert_id,
        action="resolve",
        note="已确认并处置脏数据",
    )
    assert updated.status.value == "resolved"
    assert quality.active_blocks("acme") == []
    released = quality.list_blocks("acme")
    assert all(block.active is False for block in released)
    hits = await service.retrieval_search(
        DIRTY_TOKEN, "token-sales-read", as_of=AS_OF, limit=10
    )
    assert dirty[0].event_id in [hit["doc_id"] for hit in hits["hits"]]


async def test_alert_lifecycle_and_rule_pass_releases_block(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    quality = gateway.service._quality
    dirty = _event(
        "01JQ0000000000000000000901",
        {"order_id": "order-9001", "amount": 100.0, "region": "火星区", "is_anomaly": False},
        entity_id="order-9001",
    )
    await _append_event(gateway, *dirty)
    rule_payload = {
        "rule_id": "qr-blocking-validity",
        "name": "阻断区域有效性",
        "type": "validity",
        "severity": "critical",
        "blocking": True,
        "target": {
            "source_id": "airbyte:salesforce:orders",
            "entity_type": "order",
        },
        "params": {
            "field": "region",
            "allowed_values": ["华东区", "北美区"],
            "max_invalid_ratio": 0.0,
        },
    }
    await quality.upsert_rule(rule_payload, tenant="acme", actor="admin")
    run = await quality.run_rules(
        tenant="acme", actor="admin", rule_ids=["qr-blocking-validity"], as_of=AS_OF
    )
    assert run.results[0].status == "failed"
    assert quality.active_blocks("acme")
    alert_id = run.alert_ids[0]

    acked = await quality.update_alert(
        tenant="acme", actor="admin", alert_id=alert_id, action="ack", note="排查中"
    )
    assert acked.status.value == "acknowledged"
    with pytest.raises(PlatformError) as exc_info:
        await quality.update_alert(
            tenant="acme", actor="admin", alert_id=alert_id, action="ack"
        )
    assert exc_info.value.code == "INVALID_ALERT_TRANSITION"

    fixed_payload = dict(rule_payload)
    fixed_payload["params"] = {
        "field": "region",
        "allowed_values": ["华东区", "北美区", "火星区"],
        "max_invalid_ratio": 0.0,
    }
    updated_rule = await quality.upsert_rule(fixed_payload, tenant="acme", actor="admin")
    assert updated_rule.version == 2
    rerun = await quality.run_rules(
        tenant="acme", actor="admin", rule_ids=["qr-blocking-validity"], as_of=AS_OF
    )
    assert rerun.results[0].status == "passed"
    assert quality.active_blocks("acme") == []
    resolved = await quality.update_alert(
        tenant="acme", actor="admin", alert_id=alert_id, action="resolve", note="规则版本已更新"
    )
    assert resolved.status.value == "resolved"
    assert resolved.resolution_note == "规则版本已更新"
    with pytest.raises(PlatformError) as reopen_exc:
        await quality.update_alert(
            tenant="acme", actor="admin", alert_id=alert_id, action="resolve"
        )
    assert reopen_exc.value.code == "INVALID_ALERT_TRANSITION"
    audit_tools = {item["tool"] for item in await gateway.service._audit.query(tenant="acme")}
    assert {"quality_rule_upsert", "quality_alert_update", "quality_run"} <= audit_tools


async def test_drift_service_detects_injected_shift_and_alerts(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    quality = gateway.service._quality
    target = TargetSelector(source_id="airbyte:salesforce:orders", entity_type="order")
    baseline = await quality.create_profile(
        tenant="acme", actor="admin", target=target, as_of=AS_OF
    )
    for index in range(12):
        event, payload = _event(
            f"01JQ0000000000000000001{index:03d}",
            {
                "order_id": f"order-shift-{index}",
                "amount": 90000.0 + index * 1000,
                "region": "华东区",
                "is_anomaly": False,
            },
            entity_id=f"order-shift-{index}",
        )
        await _append_event(gateway, event, payload)
    current = await quality.create_profile(
        tenant="acme", actor="admin", target=target, as_of=AS_OF
    )
    outcome = await quality.compute_drift(
        tenant="acme",
        actor="admin",
        baseline_profile_id=baseline.profile_id,
        current_profile_id=current.profile_id,
        fields=["amount"],
    )
    by_method = {item["method"]: item for item in outcome["results"]}
    assert set(by_method) == {method.value for method in DriftMethod}
    assert by_method["ks"]["drifted"] is True
    assert by_method["psi"]["drifted"] is True
    assert by_method["js"]["drifted"] is True
    assert by_method["chi_square"]["drifted"] is True
    assert by_method["chi_square"]["p_value"] < 0.05
    drift_alerts = [item for item in outcome["alerts"] if item["field"] == "amount"]
    assert drift_alerts
    assert drift_alerts[0]["kind"] == "drift"
    assert drift_alerts[0]["metrics"]["field"] == "amount"
    assert sum(1 for item in outcome["results"] if item["drifted"]) >= 4

    diagnosis = await quality.diagnose(
        tenant="acme", actor="admin", alert_id=drift_alerts[0]["alert_id"]
    )
    assert "漂移" in diagnosis.root_cause
    assert diagnosis.evidence
    assert diagnosis.remediation
    assert diagnosis.related_drifts


async def test_governance_agent_pii_recommendations_metadata_accept_and_diagnose(
    quality_gateway, quality_rules_path: Path
):
    gateway = quality_gateway
    quality = gateway.service._quality
    catalog = gateway.service._permissions.asset_catalog
    catalog.register(
        AssetRecord(
            namespace=Namespace.parse("analytics.crm.customers"),
            kind=AssetKind.TABLE,
            owner="crm-team",
            fields={"customer_id": "string"},
            tags=[],
            scopes=["sales:read"],
            source_ref="crm:customers",
        ),
        tenant="acme",
    )
    for index in range(4):
        event, payload = _event(
            f"01JQ0000000000000000002{index:03d}",
            {
                "customer_id": f"cust-{index}",
                "email": f"user{index}@example.com",
                "phone": f"1380013800{index}",
                "id_card": f"11010119900101123{index}",
                "full_name": f"客户{index}",
                "age": 20 + index,
                "is_vip": index % 2 == 0,
            },
            source_id="crm:customers",
            entity_type="customer",
            entity_id=f"cust-{index}",
            payload_schema="urn:schema:customer:v1",
            tags=("客户",),
        )
        await _append_event(gateway, event, payload)

    target = TargetSelector(
        source_id="crm:customers",
        entity_type="customer",
        asset_ref="analytics.crm.customers",
    )
    result = await quality.agent_analyze(tenant="acme", actor="admin", target=target)
    analysis = result["analysis"]
    pii_by_field = {item["field"]: item for item in analysis["pii_detections"]}
    assert pii_by_field["email"]["category"] == "email"
    assert pii_by_field["phone"]["category"] == "phone"
    assert pii_by_field["id_card"]["category"] == "id_document"
    assert any(
        item["field"] == "full_name" and item["category"] == "personal_name"
        for item in analysis["pii_detections"]
    )
    suggestion_types = {
        item["rule"]["type"] for item in analysis["rule_suggestions"]
    }
    assert {"freshness", "uniqueness", "validity"} <= suggestion_types
    metadata = analysis["metadata_suggestions"]
    assert metadata and metadata[0]["asset_ref"] == "analytics.crm.customers"
    assert "pii" in metadata[0]["add_tags"]
    assert "note" not in analysis["pii_detections"]

    suggestions = quality.list_suggestions("acme")
    assert len(suggestions) == len(analysis["suggestion_ids"])
    pii_suggestion = next(
        item for item in suggestions if item.kind.value == "pii_detection"
    )
    accepted_pii = await quality.accept_suggestion(
        tenant="acme", actor="admin", suggestion_id=pii_suggestion.suggestion_id
    )
    assert accepted_pii["applied"]["asset_ref"] == "analytics.crm.customers"
    asset = catalog.get("analytics.crm.customers", tenant="acme")
    assert "pii" in asset.tags

    metadata_suggestion = next(
        item for item in suggestions if item.kind.value == "metadata_completion"
    )
    accepted_metadata = await quality.accept_suggestion(
        tenant="acme", actor="admin", suggestion_id=metadata_suggestion.suggestion_id
    )
    updated_asset = catalog.get("analytics.crm.customers", tenant="acme")
    assert "quality-monitored" in updated_asset.tags
    assert "email" in updated_asset.fields
    assert accepted_metadata["applied"]["asset"]["full_name"] == "analytics.crm.customers"

    rule_suggestion = next(
        item for item in suggestions if item.kind.value == "rule_recommendation"
    )
    accepted_rule = await quality.accept_suggestion(
        tenant="acme", actor="admin", suggestion_id=rule_suggestion.suggestion_id
    )
    rule_payload = accepted_rule["applied"]["rule"]
    stored_rule = quality.rule_store.get_rule(rule_payload["rule_id"])
    assert stored_rule is not None
    assert stored_rule.source.value == "agent"
    assert stored_rule.source_suggestion_id == rule_suggestion.suggestion_id
    assert stored_rule.target.tenant == "acme"

    reject_suggestion = next(
        item
        for item in suggestions
        if item.status.value == "pending"
        and item.suggestion_id not in {pii_suggestion.suggestion_id, metadata_suggestion.suggestion_id, rule_suggestion.suggestion_id}
    )
    rejected = await quality.reject_suggestion(
        tenant="acme", actor="admin", suggestion_id=reject_suggestion.suggestion_id, note="重复建议"
    )
    assert rejected["suggestion"]["status"] == "rejected"
    with pytest.raises(PlatformError):
        await quality.accept_suggestion(
            tenant="acme", actor="admin", suggestion_id=reject_suggestion.suggestion_id
        )

    run = await quality.run_rules(
        tenant="acme",
        actor="admin",
        rule_ids=["qr-orders-amount-completeness"],
        as_of=AS_OF,
    )
    dirty_event, dirty_payload = _event(
        "01JQ0000000000000000002999",
        {"order_id": "order-2999", "region": "华东区", "is_anomaly": False},
        entity_id="order-2999",
    )
    await _append_event(gateway, dirty_event, dirty_payload)
    failed_run = await quality.run_rules(
        tenant="acme",
        actor="admin",
        rule_ids=["qr-orders-amount-completeness"],
        as_of=AS_OF,
    )
    assert failed_run.results[0].status == "failed"
    diagnosis = await quality.diagnose(
        tenant="acme", actor="admin", run_id=failed_run.run_id
    )
    assert "amount" in diagnosis.root_cause
    assert diagnosis.run_id_ref == failed_run.run_id
    assert diagnosis.evidence and diagnosis.remediation
    audit_tools = {
        item["tool"] for item in await gateway.service._audit.query(tenant="acme")
    }
    assert {
        "quality_agent_analyze",
        "quality_suggestion_accept",
        "quality_suggestion_reject",
        "quality_agent_diagnose",
    } <= audit_tools
    _ = run


async def test_tenant_isolation_for_quality_entities(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    quality = gateway.service._quality
    acme_target = TargetSelector(source_id="airbyte:salesforce:orders", entity_type="order")
    beta_target = TargetSelector(source_id="airbyte:salesforce:orders", entity_type="order")
    acme_profile = await quality.create_profile(
        tenant="acme", actor="admin", target=acme_target, as_of=AS_OF
    )
    beta_profile = await quality.create_profile(
        tenant="beta", actor="admin", target=beta_target, as_of=AS_OF
    )
    assert acme_profile.event_count == 3
    assert beta_profile.event_count == 1
    with pytest.raises(PlatformError) as exc_info:
        quality.get_profile("beta", acme_profile.profile_id)
    assert exc_info.value.code == "PROFILE_NOT_FOUND"

    beta_run = await quality.run_rules(
        tenant="beta",
        actor="admin",
        rule_ids=["qr-orders-amount-completeness"],
        as_of=AS_OF,
    )
    assert beta_run.tenant == "beta"
    assert quality.list_runs("acme") == []
    assert quality.list_runs("beta")[0].run_id == beta_run.run_id
    assert all(alert.tenant == "beta" for alert in quality.list_alerts("acme"))

    with pytest.raises(PlatformError) as cross_exc:
        await quality.upsert_rule(
            {
                "rule_id": "qr-cross",
                "name": "跨租户",
                "type": "completeness",
                "target": {
                    "tenant": "beta",
                    "source_id": "airbyte:salesforce:orders",
                },
                "params": {"field": "amount", "min_ratio": 1.0},
            },
            tenant="acme",
            actor="admin",
        )
    assert cross_exc.value.code == "PERMISSION_DENIED"


async def test_quality_admin_api_end_to_end(quality_gateway, quality_rules_path: Path):
    gateway = quality_gateway
    client = TestClient(create_admin_app(gateway))
    admin = {"X-Auth-Token": "token-admin"}
    beta = {"X-Auth-Token": "token-beta"}
    denied = {"X-Auth-Token": "token-sales-read"}

    assert client.get("/api/v1/quality/rules", headers=denied).status_code == 403
    rules_response = client.get("/api/v1/quality/rules", headers=admin)
    assert rules_response.status_code == 200
    rules_body = rules_response.json()
    assert rules_body["drift"]["default_methods"]
    assert len(rules_body["rules"]) == 6

    rule_payload = {
        "rule_id": "qr-api-amount-validity",
        "name": "API 金额有效性",
        "type": "validity",
        "severity": "warning",
        "blocking": False,
        "target": {
            "source_id": "airbyte:salesforce:orders",
            "entity_type": "order",
        },
        "params": {"field": "amount", "min_value": 0, "max_invalid_ratio": 0.0},
    }
    created = client.post("/api/v1/quality/rules", json=rule_payload, headers=admin)
    assert created.status_code == 200
    assert created.json()["version"] == 1
    updated = client.put(
        "/api/v1/quality/rules/qr-api-amount-validity",
        json={**rule_payload, "params": {"field": "amount", "min_value": 1, "max_invalid_ratio": 0.0}},
        headers=admin,
    )
    assert updated.status_code == 200 and updated.json()["version"] == 2
    invalid = client.post(
        "/api/v1/quality/rules",
        json={
            "rule_id": "qr-invalid",
            "name": "非法规则",
            "type": "validity",
            "params": {"field": "amount"},
        },
        headers=admin,
    )
    assert invalid.status_code == 400

    assert client.get("/api/v1/quality/rules", headers=beta).status_code == 403

    status = client.get("/api/v1/quality/status", headers=admin)
    assert status.status_code == 200 and status.json()["rules"] == 7

    profile_response = client.post(
        "/api/v1/quality/profile",
        json={
            "source_id": "airbyte:salesforce:orders",
            "entity_type": "order",
            "as_of": "2026-12-15T00:00:00Z",
        },
        headers=admin,
    )
    assert profile_response.status_code == 200
    baseline_id = profile_response.json()["profile_id"]
    assert profile_response.json()["event_count"] == 3

    dirty_event, dirty_payload = _event(
        "01JQ0000000000000000003001",
        {"order_id": "order-3001", "region": "华东区", "is_anomaly": False},
        entity_id="order-3001",
    )
    await _append_event(gateway, dirty_event, dirty_payload)
    run_response = client.post(
        "/api/v1/quality/run",
        json={
            "rule_ids": ["qr-orders-amount-completeness", "qr-api-amount-validity"],
            "as_of": "2026-12-15T00:00:00Z",
        },
        headers=admin,
    )
    assert run_response.status_code == 200
    run_body = run_response.json()
    assert run_body["summary"]["passed"] == 1
    assert run_body["summary"]["failed"] == 1
    assert run_body["summary"]["blocks"] == 1
    assert run_body["fact_ids"]
    assert client.get(
        f"/api/v1/quality/runs/{run_body['run_id']}", headers=admin
    ).status_code == 200
    assert client.get(
        f"/api/v1/quality/runs/{run_body['run_id']}", headers=beta
    ).status_code == 403

    second_profile = client.post(
        "/api/v1/quality/profile",
        json={
            "source_id": "airbyte:salesforce:orders",
            "entity_type": "order",
            "as_of": "2026-12-15T00:00:00Z",
        },
        headers=admin,
    ).json()
    drift_response = client.post(
        "/api/v1/quality/drift",
        json={
            "baseline_profile_id": baseline_id,
            "current_profile_id": second_profile["profile_id"],
            "fields": ["amount"],
        },
        headers=admin,
    )
    assert drift_response.status_code == 200
    drift_body = drift_response.json()
    assert len(drift_body["results"]) == 5
    assert drift_body["alerts"] == []

    alerts = client.get("/api/v1/quality/alerts", headers=admin).json()
    assert len(alerts) == 1 and alerts[0]["kind"] == "rule_violation"
    alert_id = alerts[0]["alert_id"]
    acked = client.patch(
        f"/api/v1/quality/alerts/{alert_id}",
        json={"action": "ack", "note": "排查中"},
        headers=admin,
    )
    assert acked.status_code == 200 and acked.json()["status"] == "acknowledged"
    resolved = client.patch(
        f"/api/v1/quality/alerts/{alert_id}",
        json={"action": "resolve", "note": "已修复"},
        headers=admin,
    )
    assert resolved.status_code == 200 and resolved.json()["status"] == "resolved"
    assert all(
        block["active"] is False
        for block in client.get("/api/v1/quality/blocks", headers=admin).json()
    )
    facts = client.get("/api/v1/quality/facts", headers=admin).json()
    assert len(facts) == 2
    assert client.get("/api/v1/quality/profiles", headers=admin).json()
    assert client.get(
        f"/api/v1/quality/profiles/{baseline_id}", headers=beta
    ).status_code == 403

    analyze = client.post(
        "/api/v1/quality/agent/analyze",
        json={
            "source_id": "airbyte:salesforce:orders",
            "entity_type": "order",
        },
        headers=admin,
    )
    assert analyze.status_code == 200
    analysis_body = analyze.json()
    assert analysis_body["analysis"]["analyzed_events"] == 4
    suggestions = client.get(
        "/api/v1/quality/agent/suggestions", headers=admin
    ).json()
    assert suggestions
    suggestion_id = suggestions[0]["suggestion_id"]
    accept = client.post(
        f"/api/v1/quality/agent/suggestions/{suggestion_id}/accept",
        json={"note": "API 采纳"},
        headers=admin,
    )
    assert accept.status_code == 200
    assert accept.json()["suggestion"]["status"] == "accepted"

    diagnose = client.post(
        "/api/v1/quality/agent/diagnose",
        json={"run_id": run_body["run_id"]},
        headers=admin,
    )
    assert diagnose.status_code == 200
    assert "amount" in diagnose.json()["root_cause"]
    assert diagnose.json()["run_id_ref"] == run_body["run_id"]
    assert client.delete(
        "/api/v1/quality/rules/qr-api-amount-validity", headers=admin
    ).status_code == 204
    assert client.delete(
        "/api/v1/quality/rules/qr-api-amount-validity", headers=admin
    ).status_code == 404
    assert client.patch(
        "/api/v1/quality/alerts/not-exist",
        json={"action": "resolve"},
        headers=admin,
    ).status_code == 404
    audit = client.get("/api/v1/audit", headers=admin).json()
    tools = {item["tool"] for item in audit}
    assert {
        "quality_rule_upsert",
        "quality_rule_delete",
        "quality_profile",
        "quality_run",
        "quality_drift",
        "quality_agent_analyze",
        "quality_suggestion_accept",
        "quality_alert_update",
        "quality_agent_diagnose",
    } <= tools
