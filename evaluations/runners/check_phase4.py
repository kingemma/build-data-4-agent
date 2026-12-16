"""Phase 4 能力评测执行器：质量规则、剖析、五种漂移、质量 fact 阻断与治理 Agent 闭环。"""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.catalog.models import AssetKind, AssetRecord, Namespace
from core.context_gateway import bootstrap_gateway
from core.errors import ContractViolationError, PlatformError, QualityBlockedError, QualityFactExpiredError
from core.models import ACL, EntityRef, SourceProvenance, SourceType, UnifiedEvent
from core.quality import (
    DriftMethod,
    DriftSettings,
    QualityRule,
    QualityRuleStore,
    RuleType,
    TargetSelector,
)
from core.quality.drift import compute_drift
from core.quality.engine import build_profile

DATASET_PATH = Path(__file__).resolve().parent.parent / "datasets" / "phase4_cases.json"
REPO_RULES = Path(__file__).resolve().parent.parent.parent / "config" / "quality_rules.yaml"


def _load_dataset() -> dict[str, Any]:
    with DATASET_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _event(
    event_id: str,
    payload: dict[str, Any],
    *,
    source_id: str,
    entity_type: str,
    entity_id: str,
    payload_schema: str,
    tenant: str = "acme",
    scopes: tuple[str, ...] = ("sales:read",),
    tags: tuple[str, ...] = ("订单",),
    moment: datetime | None = None,
) -> UnifiedEvent:
    event_time = moment or datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
    return UnifiedEvent(
        event_id=event_id,
        source_id=source_id,
        source_type=SourceType.BUSINESS_SYSTEM,
        event_time=event_time,
        ingest_time=event_time + timedelta(seconds=5),
        entity_ref=EntityRef(type=entity_type, id=entity_id),
        payload_schema=payload_schema,
        payload_ref=f"s3://quality-eval/{event_id}.json",
        semantic_tags=list(tags),
        provenance=SourceProvenance(
            adapter="eval", connector_version="1.0.0", upstream_cursor=event_id
        ),
        acl=ACL(tenant=tenant, scopes=list(scopes)),
    )


async def _append(gateway, event: UnifiedEvent, payload: dict[str, Any]) -> None:
    gateway.service._resolver.payload_store.add(event.payload_ref, payload)
    await gateway.service._store.append(event)


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    data_dir = Path(isolate_runtime("phase4"))
    rules_copy = data_dir / "quality_rules.yaml"
    if not rules_copy.exists():
        shutil.copy(REPO_RULES, rules_copy)
    import os

    os.environ["PLATFORM_QUALITY_RULES_PATH"] = str(rules_copy)

    dataset = _load_dataset()
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    store = QualityRuleStore()
    document = store.load_document()
    bad_round = False
    try:
        QualityRule.model_validate(
            {"rule_id": "bad", "name": "bad", "type": "validity", "params": {"field": "x"}}
        )
    except ValueError:
        bad_round = True
    check(
        "P4-规则声明 五类规则 YAML 加载且非法规则 fail-closed",
        {rule.type for rule in document.rules} == set(RuleType)
        and document.fact_validity_minutes > 0
        and bad_round
        and all(
            method.value in {item.value for item in DriftMethod}
            for method in document.drift.default_methods
        ),
        f"rules={len(document.rules)}",
    )

    # 纯函数：漂移 5 方法 identical vs shifted
    base_entries = [
        (
            _event(
                f"01JQ{index:022d}",
                {"score": float(index), "color": "red" if index % 2 else "blue"},
                source_id="eval:drift",
                entity_type="metric",
                entity_id=f"m-{index}",
                payload_schema="urn:schema:eval:v1",
            ),
            {"score": float(index), "color": "red" if index % 2 else "blue"},
        )
        for index in range(1, 11)
    ]
    same_docs = [dict(payload) for _, payload in base_entries]
    shift_docs = [
        {"score": float(index + 100), "color": "green" if index % 2 else "yellow"}
        for index in range(1, 11)
    ]
    shift_entries = [
        (
            event.model_copy(update={"event_id": f"01JQ{500 + i:022d}"}),
            shift_docs[i],
        )
        for i, (event, _) in enumerate(base_entries)
    ]
    target = TargetSelector(tenant="acme")
    baseline_profile = build_profile(
        tenant="acme", target=target, entries=base_entries, as_of=_parse_time(dataset["as_of"])
    )
    same_profile = build_profile(
        tenant="acme",
        target=target,
        entries=[(event, doc) for (event, _), doc in zip(base_entries, same_docs)],
        as_of=_parse_time(dataset["as_of"]),
    )
    shifted_profile = build_profile(
        tenant="acme", target=target, entries=shift_entries, as_of=_parse_time(dataset["as_of"])
    )
    settings = DriftSettings()
    five_methods = list(DriftMethod)
    identical_ok = all(
        compute_drift(
            baseline_profile.fields[field],
            same_profile.fields[field],
            method,
            settings,
        )["drifted"]
        is False
        for field in ("score", "color")
        for method in five_methods
    )
    shifted_all = all(
        compute_drift(
            baseline_profile.fields[field],
            shifted_profile.fields[field],
            method,
            settings,
        )["drifted"]
        is True
        for field in ("score", "color")
        for method in five_methods
    )
    chi = compute_drift(
        baseline_profile.fields["score"],
        shifted_profile.fields["score"],
        DriftMethod.CHI_SQUARE,
        settings,
    )
    check(
        "P4-漂移 五种方法（KS/PSI/Wasserstein/卡方/JS）可区分分布一致与漂移",
        identical_ok and shifted_all and chi["p_value"] is not None and chi["p_value"] < 0.05,
        f"identical={identical_ok}, shifted={shifted_all}, chi_p={chi['p_value']:.6f}",
    )

    gateway = await bootstrap_gateway()
    service = gateway.service
    quality = service._quality
    as_of = _parse_time(dataset["as_of"])

    orders_target = TargetSelector(
        source_id="airbyte:salesforce:orders", entity_type="order"
    )
    profile = await quality.create_profile(
        tenant="acme", actor="eval", target=orders_target, as_of=as_of
    )
    amount = profile.fields["amount"]
    region = profile.fields["region"]
    check(
        "P4-剖析 字段统计（完整/缺失/去重/直方图/分类分布）落盘",
        profile.event_count == dataset["drift_case"]["baseline_count"]
        and amount.kind == "numeric"
        and amount.null_count == 0
        and amount.distinct_count == 3
        and sum(item["count"] for item in amount.bins) == 3.0
        and region.value_counts == {"华东区": 2, "北美区": 1}
        and quality.get_profile("acme", profile.profile_id).profile_id == profile.profile_id,
        f"events={profile.event_count}, fields={len(profile.fields)}",
    )

    dirty_case = dataset["dirty_order"]
    dirty_event = _event(
        dirty_case["event_id"],
        dirty_case["payload"],
        source_id="airbyte:salesforce:orders",
        entity_type="order",
        entity_id=dirty_case["entity_id"],
        payload_schema="urn:schema:order:v1",
    )
    await _append(gateway, dirty_event, dirty_case["payload"])
    run = await quality.run_rules(
        tenant="acme",
        actor="eval",
        rule_ids=[dirty_case["rule_id"]],
        as_of=as_of,
    )
    result = run.results[0]
    alert = quality.list_alerts("acme")[0] if quality.list_alerts("acme") else None
    blocks = quality.active_blocks("acme")
    check(
        "P4-注入脏数据 质量规则发现、告警并建立阻断",
        result.status == "failed"
        and result.score == 0.75
        and result.violating_event_ids == [dirty_case["event_id"]]
        and alert is not None
        and alert.alert_id == result.alert_id
        and alert.kind.value == "rule_violation"
        and len(blocks) == 1
        and blocks[0].event_ids == [dirty_case["event_id"]],
        f"status={result.status}, score={result.score}, alerts={len(quality.list_alerts('acme'))}",
    )

    fact_id = result.fact_id
    fact_record = quality.get_quality_fact("acme", fact_id)
    fact_payload = await service.get_fact(fact_id, "token-sales-read")
    explained = await service.explain_provenance(fact_id, "token-sales-read")
    past = datetime(2020, 1, 2, tzinfo=timezone.utc)
    expired_raised = False
    try:
        quality.get_quality_fact("acme", fact_id, now=past + timedelta(days=3650))
    except QualityFactExpiredError:
        expired_raised = True
    check(
        "P4-质量 fact 带 provenance/有效期，可 get_fact/explain_provenance，过期拒绝",
        fact_record.fact.provenance[0].startswith("quality://acme/runs/")
        and fact_record.fact.valid_to > fact_record.fact.valid_from
        and fact_record.fact.metric_urn == "urn:metric:quality_completeness:v1"
        and fact_payload["fact"]["fact_id"] == fact_id
        and fact_payload["quality"]["status"] == "failed"
        and any(node["node"] == "quality_rule" for node in explained["chain"])
        and expired_raised,
        f"fact={fact_id}",
    )

    blocked_token = dirty_case["token"]
    blocked_raised = False
    try:
        await service.retrieval_search(blocked_token, "token-sales-read", as_of=as_of, limit=10)
    except QualityBlockedError as exc:
        blocked_raised = exc.code == "QUALITY_BLOCKED" and dirty_case["rule_id"] in exc.rule_ids
    blocked_context = False
    try:
        await service.search_context(blocked_token, "token-sales-read", as_of=as_of)
    except QualityBlockedError:
        blocked_context = True
    blocked_fact = False
    try:
        await service.get_fact(f"fact-{dirty_case['event_id']}", "token-sales-read")
    except QualityBlockedError:
        blocked_fact = True
    clean_hits = await service.retrieval_search(
        "华东区 订单", "token-sales-read", as_of=as_of, limit=10
    )
    audit_rows = await service._audit.query(tenant="acme")
    blocked_audit = [
        row for row in audit_rows if row["decision"] == "deny" and "质量规则阻断" in row["reason"]
    ]
    check(
        "P4-坏数据阻断 脏事件不可检索/get_fact，其他数据正常，拒绝写审计",
        blocked_raised
        and blocked_context
        and blocked_fact
        and clean_hits["hits"]
        and all(hit["doc_id"] != dirty_case["event_id"] for hit in clean_hits["hits"])
        and bool(blocked_audit),
        f"clean_hits={len(clean_hits['hits'])}, denied={len(blocked_audit)}",
    )

    # 漂移：注入偏移批次后对同一目标再次剖析并与基线比较
    drift_case = dataset["drift_case"]
    for index in range(drift_case["shift_events"]):
        event = _event(
            f"01JQ{600 + index:022d}",
            {
                "order_id": f"order-shift-{index}",
                "amount": drift_case["shift_base_amount"] + index * 1000.0,
                "region": "华东区",
                "is_anomaly": False,
            },
            source_id="airbyte:salesforce:orders",
            entity_type="order",
            entity_id=f"order-shift-{index}",
            payload_schema="urn:schema:order:v1",
        )
        payload = {
            "order_id": f"order-shift-{index}",
            "amount": drift_case["shift_base_amount"] + index * 1000.0,
            "region": "华东区",
            "is_anomaly": False,
        }
        await _append(gateway, event, payload)
    current_profile = await quality.create_profile(
        tenant="acme", actor="eval", target=orders_target, as_of=as_of
    )
    drift_outcome = await quality.compute_drift(
        tenant="acme",
        actor="eval",
        baseline_profile_id=profile.profile_id,
        current_profile_id=current_profile.profile_id,
        fields=[drift_case["field"]],
    )
    drifts_by_method = {item["method"]: item for item in drift_outcome["results"]}
    drift_alerts = drift_outcome["alerts"]
    drift_audit_tools = {row["tool"] for row in await service._audit.query(tenant="acme")}
    check(
        "P4-漂移检测 注入偏移批次被发现并产生漂移告警与审计",
        all(
            drifts_by_method[method]["drifted"] is True
            for method in drift_case["expected_drifted_methods"]
        )
        and len(drift_outcome["results"]) == 5
        and drift_alerts
        and drift_alerts[0]["kind"] == "drift"
        and drift_alerts[0]["field"] == drift_case["field"]
        and "quality_drift" in drift_audit_tools,
        f"drifted={sum(1 for item in drift_outcome['results'] if item['drifted'])}, alerts={len(drift_alerts)}",
    )

    # 告警处置闭环：确认 → 处置释放阻断
    ack = await quality.update_alert(
        tenant="acme", actor="eval", alert_id=alert.alert_id, action="ack", note="已确认"
    )
    resolved = await quality.update_alert(
        tenant="acme", actor="eval", alert_id=alert.alert_id, action="resolve", note="已修复"
    )
    hits_after_release = await service.retrieval_search(
        blocked_token, "token-sales-read", as_of=as_of, limit=10
    )
    check(
        "P4-告警处置闭环 ack→resolve 释放阻断，数据恢复可见并写审计",
        ack.status.value == "acknowledged"
        and resolved.status.value == "resolved"
        and quality.active_blocks("acme") == []
        and dirty_case["event_id"] in [hit["doc_id"] for hit in hits_after_release["hits"]]
        and any(
            row["tool"] == "quality_alert_update" and row["decision"] == "allow"
            for row in await service._audit.query(tenant="acme")
        ),
        f"released_hits={len(hits_after_release['hits'])}",
    )

    # 治理 Agent：PII 识别、规则推荐、元数据补齐、建议采纳与根因诊断
    asset_ref = dataset["pii_asset"]
    catalog = service._permissions.asset_catalog
    catalog.register(
        AssetRecord(
            namespace=Namespace.parse(asset_ref),
            kind=AssetKind.TABLE,
            owner="crm-team",
            fields={"customer_id": "string"},
            tags=[],
            scopes=["sales:read"],
            source_ref=dataset["pii_source_id"],
        ),
        tenant="acme",
    )
    for item in dataset["pii_events"]:
        event = _event(
            item["event_id"],
            item["payload"],
            source_id=dataset["pii_source_id"],
            entity_type="customer",
            entity_id=item["entity_id"],
            payload_schema="urn:schema:customer:v1",
            tags=("客户",),
        )
        await _append(gateway, event, item["payload"])
    pii_target = TargetSelector(
        source_id=dataset["pii_source_id"],
        entity_type="customer",
        asset_ref=asset_ref,
    )
    analyze = await quality.agent_analyze(
        tenant="acme", actor="eval", target=pii_target
    )
    analysis = analyze["analysis"]
    pii_fields = {item["field"]: item["category"] for item in analysis["pii_detections"]}
    suggestion_kinds = {item.kind.value for item in quality.list_suggestions("acme")}
    check(
        "P4-治理 Agent 分析 PII 识别/规则推荐/元数据补齐建议并持久化",
        pii_fields.get("email") == "email"
        and pii_fields.get("phone") == "phone"
        and pii_fields.get("id_card") == "id_document"
        and analysis["metadata_suggestions"]
        and {item["rule"]["type"] for item in analysis["rule_suggestions"]}
        >= {"freshness", "uniqueness", "validity"}
        and {"pii_detection", "rule_recommendation", "metadata_completion"}
        <= suggestion_kinds,
        f"pii={len(pii_fields)}, rules={len(analysis['rule_suggestions'])}, kinds={sorted(suggestion_kinds)}",
    )

    suggestions = quality.list_suggestions("acme")
    rule_suggestion = next(
        item for item in suggestions if item.kind.value == "rule_recommendation"
    )
    metadata_suggestion = next(
        item for item in suggestions if item.kind.value == "metadata_completion"
    )
    pii_suggestion = next(
        item for item in suggestions if item.kind.value == "pii_detection"
    )
    accepted_rule = await quality.accept_suggestion(
        tenant="acme", actor="eval", suggestion_id=rule_suggestion.suggestion_id
    )
    accepted_meta = await quality.accept_suggestion(
        tenant="acme", actor="eval", suggestion_id=metadata_suggestion.suggestion_id
    )
    await quality.accept_suggestion(
        tenant="acme", actor="eval", suggestion_id=pii_suggestion.suggestion_id
    )
    rejected_candidate = next(
        item
        for item in suggestions
        if item.status.value == "pending"
        and item.suggestion_id
        not in {
            rule_suggestion.suggestion_id,
            metadata_suggestion.suggestion_id,
            pii_suggestion.suggestion_id,
        }
    )
    rejected = await quality.reject_suggestion(
        tenant="acme",
        actor="eval",
        suggestion_id=rejected_candidate.suggestion_id,
        note="重复建议",
    )
    stored_rule = quality.rule_store.get_rule(
        accepted_rule["applied"]["rule"]["rule_id"]
    )
    asset = catalog.get(asset_ref, tenant="acme")
    check(
        "P4-规则沉淀与元数据补齐 人工采纳后写入规则/资产并写审计",
        stored_rule is not None
        and stored_rule.source.value == "agent"
        and stored_rule.source_suggestion_id == rule_suggestion.suggestion_id
        and "pii" in asset.tags
        and "quality-monitored" in asset.tags
        and "email" in asset.fields
        and accepted_meta["applied"]["asset"]["full_name"] == asset_ref
        and rejected["suggestion"]["status"] == "rejected",
        f"rule={stored_rule.rule_id if stored_rule else '-'}",
    )

    diagnosis = await quality.diagnose(tenant="acme", actor="eval", run_id=run.run_id)
    drift_diagnosis = await quality.diagnose(
        tenant="acme", actor="eval", alert_id=drift_alerts[0]["alert_id"]
    )
    check(
        "P4-根因诊断 规则失败与漂移告警均输出根因/证据/处置建议",
        "amount" in diagnosis.root_cause
        and diagnosis.evidence
        and diagnosis.remediation
        and "漂移" in drift_diagnosis.root_cause
        and drift_diagnosis.related_drifts,
        f"rule_root={diagnosis.root_cause[:40]}",
    )

    # Admin API 端到端
    client = TestClient(create_admin_app(gateway))
    admin_headers = {"X-Auth-Token": "token-admin"}
    status_resp = client.get("/api/v1/quality/status", headers=admin_headers)
    rules_resp = client.get("/api/v1/quality/rules", headers=admin_headers)
    profile_resp = client.post(
        "/api/v1/quality/profile",
        headers=admin_headers,
        json={
            "source_id": "airbyte:salesforce:orders",
            "entity_type": "order",
            "as_of": dataset["as_of"],
        },
    )
    alerts_resp = client.get("/api/v1/quality/alerts", headers=admin_headers)
    denied_resp = client.get(
        "/api/v1/quality/rules", headers={"X-Auth-Token": "token-sales-read"}
    )
    quality_view = Path("web/src/views/QualityView.vue").read_text(encoding="utf-8")
    router_source = Path("web/src/router/index.ts").read_text(encoding="utf-8")
    menu_source = Path("web/src/App.vue").read_text(encoding="utf-8")
    check(
        "P4-Admin API 与前端 质量端点鉴权/运行/告警可读，前端质量页路由与菜单已接入",
        status_resp.status_code == 200
        and status_resp.json()["profiles"] >= 3
        and rules_resp.status_code == 200
        and len(rules_resp.json()["rules"]) >= 6
        and profile_resp.status_code == 200
        and alerts_resp.status_code == 200
        and len(alerts_resp.json()) >= 2
        and denied_resp.status_code == 403
        and "/quality" in router_source
        and "数据质量" in menu_source
        and "/quality/agent/suggestions" in Path("web/src/api/client.ts").read_text(encoding="utf-8")
        and "运行治理分析" in quality_view,
        (
            f"profiles={status_resp.json().get('profiles')}, "
            f"alerts={len(alerts_resp.json())}, denied={denied_resp.status_code}"
        ),
    )

    for name, ok, detail in results:
        print(
            f"[{'PASS' if ok else 'FAIL'}] {name}"
            + (f" — {detail}" if detail else "")
        )
    await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
