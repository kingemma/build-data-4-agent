"""质量域服务：规则 CRUD、剖析与规则运行、漂移、告警处置、阻断、质量 fact 与治理 Agent 编排。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import ValidationError

from core.catalog.models import AssetRecord
from core.errors import (
    ContractViolationError,
    FactNotFoundError,
    PermissionDeniedError,
    PlatformError,
    QualityFactExpiredError,
)
from core.models import Fact, UnifiedEvent, new_ulid
from core.normalization.event_store import EventStore
from core.quality.drift import compute_drift
from core.quality.engine import (
    build_profile,
    evaluate_rule,
    filter_entries,
    resolve_reference_time,
    target_key,
    validate_target,
)
from core.quality.governance_agent import GovernanceAgent
from core.quality.models import (
    AgentRun,
    AgentSuggestion,
    AlertKind,
    AlertStatus,
    DriftMethod,
    DriftResult,
    QualityAlert,
    QualityBlock,
    QualityFact,
    QualityProfile,
    QualityRule,
    QualityRun,
    RuleResult,
    RuleSource,
    RootCauseDiagnosis,
    Severity,
    SuggestionKind,
    SuggestionStatus,
    TargetSelector,
    new_id,
    utc_now,
)
from core.quality.rules import QualityRuleStore
from core.quality.store import QualityStore


class QualityService:
    def __init__(
        self,
        *,
        event_store: EventStore,
        payload_store: Any,
        audit: Any,
        rule_store: QualityRuleStore | None = None,
        store: QualityStore | None = None,
        asset_catalog: Any | None = None,
        data_policy_store: Any | None = None,
    ) -> None:
        self._events = event_store
        self._payloads = payload_store
        self._audit = audit
        self._rules = rule_store or QualityRuleStore()
        self._store = store or QualityStore()
        self._assets = asset_catalog
        self._data_policy_store = data_policy_store
        self._agent = GovernanceAgent()

    @property
    def store(self) -> QualityStore:
        return self._store

    @property
    def rule_store(self) -> QualityRuleStore:
        return self._rules

    # ---- 审计 ----

    async def _audit_write(
        self,
        *,
        subject: str,
        tenant: str,
        tool: str,
        params: dict[str, Any],
        decision: str = "allow",
        reason: str = "",
        provenance_ids: list[str] | None = None,
    ) -> None:
        await self._audit.record(
            subject=subject,
            tenant=tenant,
            tool=tool,
            param_summary=params,
            decision=decision,
            reason=reason,
            provenance_ids=provenance_ids or [],
            duration_ms=0,
        )

    # ---- 目标与事件加载 ----

    def _scoped_target(self, tenant: str, target: TargetSelector) -> TargetSelector:
        if target.tenant and target.tenant != tenant:
            raise PermissionDeniedError("禁止跨租户访问质量目标")
        validate_target(target)
        return target.model_copy(update={"tenant": tenant})

    async def _load_entries(
        self, tenant: str, target: TargetSelector, as_of: datetime
    ) -> list[tuple[UnifiedEvent, dict[str, Any] | None]]:
        events = await self._events.search(
            tenant=tenant, query="", as_of=as_of, limit=10000
        )
        entries: list[tuple[UnifiedEvent, dict[str, Any] | None]] = []
        for event in events:
            if not target.matches_event(
                source_id=event.source_id, entity_type=event.entity_ref.type
            ):
                continue
            try:
                payload = await self._payloads.load(event.payload_ref)
            except KeyError:
                payload = None
            except Exception:
                payload = None
            entries.append((event, payload if isinstance(payload, dict) else None))
        return entries

    # ---- 规则 ----

    def list_rules(self, tenant: str) -> dict[str, Any]:
        document = self._rules.load_document()
        rules = [
            rule
            for rule in document.rules
            if rule.target.tenant is None or rule.target.tenant == tenant
        ]
        return {
            "version": document.version,
            "fact_validity_minutes": document.fact_validity_minutes,
            "drift": document.drift.model_dump(mode="json"),
            "rules": [rule.model_dump(mode="json") for rule in rules],
        }

    async def upsert_rule(
        self, payload: dict[str, Any], *, tenant: str, actor: str
    ) -> QualityRule:
        data = dict(payload)
        target_raw = dict(data.get("target") or {})
        if target_raw.get("tenant") and target_raw.get("tenant") != tenant:
            raise PermissionDeniedError("禁止创建跨租户质量规则")
        target_raw["tenant"] = tenant
        data["target"] = target_raw
        data["source"] = data.get("source") or RuleSource.MANUAL.value
        data["created_by"] = actor
        data.pop("version", None)
        for timestamp_field in ("created_at", "updated_at"):
            data.pop(timestamp_field, None)
        try:
            rule = QualityRule.model_validate(data)
        except ValidationError as exc:
            raise ContractViolationError(f"质量规则校验失败: {exc}") from exc
        existing = self._rules.get_rule(rule.rule_id)
        if existing is not None and existing.target.tenant not in (None, tenant):
            raise PermissionDeniedError("禁止修改其他租户的质量规则")
        stored = self._rules.upsert_rule(rule, actor=actor)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_rule_upsert",
            params={"rule_id": stored.rule_id, "type": stored.type.value, "version": stored.version},
            provenance_ids=[f"quality_rule://{stored.rule_id}@v{stored.version}"],
        )
        return stored

    async def delete_rule(self, rule_id: str, *, tenant: str, actor: str) -> None:
        existing = self._rules.get_rule(rule_id)
        if existing is None:
            raise PlatformError(f"质量规则不存在: {rule_id}", code="RULE_NOT_FOUND")
        if existing.target.tenant not in (None, tenant):
            raise PermissionDeniedError("禁止删除其他租户的质量规则")
        self._rules.delete_rule(rule_id)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_rule_delete",
            params={"rule_id": rule_id},
            provenance_ids=[f"quality_rule://{rule_id}"],
        )

    # ---- 剖析 ----

    async def create_profile(
        self,
        *,
        tenant: str,
        actor: str,
        target: TargetSelector,
        as_of: datetime | None = None,
    ) -> QualityProfile:
        scoped = self._scoped_target(tenant, target)
        reference = resolve_reference_time(as_of)
        entries = await self._load_entries(tenant, scoped, reference)
        profile = build_profile(
            tenant=tenant,
            target=scoped,
            entries=entries,
            as_of=reference,
        )
        self._store.save_profile(profile)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_profile",
            params={
                "profile_id": profile.profile_id,
                "target": scoped.model_dump(mode="json"),
                "as_of": reference.isoformat(),
                "event_count": profile.event_count,
                "fields": len(profile.fields),
            },
            provenance_ids=[profile.profile_id],
        )
        return profile

    def list_profiles(self, tenant: str, *, limit: int = 100) -> list[QualityProfile]:
        return self._store.list_profiles(tenant, limit=limit)

    def get_profile(self, tenant: str, profile_id: str) -> QualityProfile:
        profile = self._store.get_profile(tenant, profile_id)
        if profile is None:
            raise PlatformError(
                f"剖析结果不存在: {profile_id}", code="PROFILE_NOT_FOUND"
            )
        return profile

    # ---- 规则运行 ----

    def _build_quality_fact(
        self,
        *,
        tenant: str,
        rule: QualityRule,
        outcome: dict[str, Any],
        run_id: str,
        validity_minutes: float,
        started_at: datetime,
    ) -> QualityFact:
        status = str(outcome["status"])
        score = outcome.get("score")
        value = float(score) if score is not None else None
        passed = status == "passed"
        fact = Fact(
            fact_id=f"qfact-{new_ulid()}",
            claim=(
                f"质量规则 {rule.rule_id}（{rule.name}）对 {rule.target.label} "
                f"{'通过' if passed else '失败'}：{outcome.get('message', '')}"
            ),
            value=value,
            metric_urn=f"urn:metric:quality_{rule.type.value}:v1",
            valid_from=started_at,
            valid_to=started_at + timedelta(minutes=validity_minutes),
            provenance=[
                f"quality://{tenant}/runs/{run_id}",
                f"rule://{rule.rule_id}@v{rule.version}",
                f"target://{rule.target.label}",
            ],
            confidence=1.0,
        )
        return QualityFact(
            tenant=tenant,
            fact=fact,
            rule_id=rule.rule_id,
            run_id=run_id,
            target=rule.target.model_copy(update={"tenant": tenant}),
            status="passed" if passed else "failed",
            metrics=dict(outcome.get("metrics") or {}),
        )

    def _replace_block(
        self,
        *,
        tenant: str,
        rule: QualityRule,
        run_id: str,
        event_ids: list[str],
        reason: str,
        actor: str,
    ) -> QualityBlock:
        target = rule.target.model_copy(update={"tenant": tenant})
        key = target_key(target)
        for existing in self._store.active_blocks(tenant):
            if existing.rule_id == rule.rule_id and target_key(existing.target) == key:
                self._store.release_blocks(
                    tenant,
                    block_id=existing.block_id,
                    released_by=actor,
                    reason="规则重跑更新阻断范围",
                )
        block = QualityBlock(
            tenant=tenant,
            rule_id=rule.rule_id,
            run_id=run_id,
            target=target,
            event_ids=event_ids,
            reason=reason,
        )
        return self._store.save_block(block)

    def _release_rule_blocks(
        self, *, tenant: str, rule: QualityRule, actor: str, reason: str
    ) -> list[QualityBlock]:
        target = rule.target.model_copy(update={"tenant": tenant})
        key = target_key(target)
        released: list[QualityBlock] = []
        for existing in self._store.active_blocks(tenant):
            if existing.rule_id == rule.rule_id and target_key(existing.target) == key:
                released.extend(
                    self._store.release_blocks(
                        tenant,
                        block_id=existing.block_id,
                        released_by=actor,
                        reason=reason,
                    )
                )
        return released

    async def run_rules(
        self,
        *,
        tenant: str,
        actor: str,
        rule_ids: list[str] | None = None,
        as_of: datetime | None = None,
    ) -> QualityRun:
        started_at = datetime.now(timezone.utc)
        reference = resolve_reference_time(as_of)
        run_id = new_id("run")
        document = self._rules.load_document()
        available = [
            rule
            for rule in document.rules
            if rule.target.tenant is None or rule.target.tenant == tenant
        ]
        if rule_ids:
            wanted = list(dict.fromkeys(rule_ids))
            by_id = {rule.rule_id: rule for rule in available}
            missing = [rule_id for rule_id in wanted if rule_id not in by_id]
            if missing:
                raise PlatformError(
                    f"质量规则不存在或不可见: {', '.join(missing)}",
                    code="RULE_NOT_FOUND",
                )
            selected = [by_id[rule_id] for rule_id in wanted]
        else:
            selected = available
        selected = [rule for rule in selected if rule.enabled]

        all_entries = await self._load_entries(
            tenant, TargetSelector(tenant=tenant), reference
        )
        profiles: dict[str, QualityProfile] = {}
        for rule in selected:
            scoped_target = self._scoped_target(tenant, rule.target)
            key = target_key(scoped_target)
            if key in profiles:
                continue
            profile = build_profile(
                tenant=tenant,
                target=scoped_target,
                entries=all_entries,
                as_of=reference,
                captured_at=started_at,
            )
            self._store.save_profile(profile)
            profiles[key] = profile

        results: list[RuleResult] = []
        alert_ids: list[str] = []
        fact_ids: list[str] = []
        block_ids: list[str] = []
        for rule in selected:
            scoped_target = self._scoped_target(tenant, rule.target)
            outcome = evaluate_rule(rule, all_entries, as_of=reference)
            result = RuleResult(
                rule_id=rule.rule_id,
                rule_type=rule.type,
                target=scoped_target,
                field=rule.primary_field,
                status=outcome["status"],
                score=outcome.get("score"),
                event_count=int(outcome.get("event_count", 0)),
                violating_event_ids=list(outcome.get("violating_event_ids") or []),
                metrics=dict(outcome.get("metrics") or {}),
                message=str(outcome.get("message") or ""),
            )
            if result.status == "skipped":
                results.append(result)
                continue
            alert_id: str | None = None
            block_id: str | None = None
            if result.status == "failed":
                block: QualityBlock | None = None
                if rule.blocking:
                    if rule.type.value == "freshness":
                        block_event_ids: list[str] = []
                    else:
                        block_event_ids = result.violating_event_ids
                    block = self._replace_block(
                        tenant=tenant,
                        rule=rule,
                        run_id=run_id,
                        event_ids=block_event_ids,
                        reason=f"质量规则 {rule.rule_id} 失败: {result.message}",
                        actor=actor,
                    )
                    block_id = block.block_id
                    block_ids.append(block.block_id)
                alert = QualityAlert(
                    tenant=tenant,
                    kind=AlertKind.RULE_VIOLATION,
                    rule_id=rule.rule_id,
                    run_id=run_id,
                    field=rule.primary_field,
                    severity=rule.severity,
                    message=result.message,
                    metrics=dict(result.metrics),
                    block_id=block_id,
                )
                self._store.save_alert(alert)
                alert_id = alert.alert_id
                alert_ids.append(alert_id)
                if block is not None and block.alert_id is None:
                    self._store.save_block(
                        block.model_copy(update={"alert_id": alert_id})
                    )
            elif rule.blocking:
                self._release_rule_blocks(
                    tenant=tenant,
                    rule=rule,
                    actor=actor,
                    reason="规则重跑通过",
                )
            fact_record = self._build_quality_fact(
                tenant=tenant,
                rule=rule,
                outcome=outcome,
                run_id=run_id,
                validity_minutes=document.fact_validity_minutes,
                started_at=started_at,
            )
            self._store.save_fact(fact_record)
            fact_ids.append(fact_record.fact.fact_id)
            result = result.model_copy(
                update={
                    "alert_id": alert_id,
                    "fact_id": fact_record.fact.fact_id,
                    "block_id": block_id,
                }
            )
            results.append(result)

        finished_at = datetime.now(timezone.utc)
        run = QualityRun(
            run_id=run_id,
            tenant=tenant,
            started_at=started_at,
            finished_at=finished_at,
            as_of=reference,
            triggered_by=actor,
            rule_ids=[rule.rule_id for rule in selected],
            profile_ids=[profile.profile_id for profile in profiles.values()],
            results=results,
            alert_ids=alert_ids,
            fact_ids=fact_ids,
            block_ids=block_ids,
            summary={
                "rules": len(results),
                "passed": sum(1 for item in results if item.status == "passed"),
                "failed": sum(1 for item in results if item.status == "failed"),
                "skipped": sum(1 for item in results if item.status == "skipped"),
                "alerts": len(alert_ids),
                "facts": len(fact_ids),
                "blocks": len(block_ids),
            },
        )
        self._store.save_run(run)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_run",
            params={
                "run_id": run_id,
                "rule_ids": run.rule_ids,
                "summary": run.summary,
                "as_of": reference.isoformat(),
            },
            provenance_ids=[run_id, *fact_ids],
        )
        return run

    async def record_expectation_alert(
        self,
        *,
        tenant: str,
        actor: str,
        pipeline_id: str,
        run_id: str,
        expectation_id: str,
        message: str,
        severity: str,
        metrics: dict[str, Any] | None = None,
    ) -> QualityAlert:
        """管线 expectation 失败时写入质量告警，进入统一告警处置与治理闭环。"""
        alert = QualityAlert(
            tenant=tenant,
            kind=AlertKind.EXPECTATION,
            run_id=run_id,
            severity=(
                Severity.CRITICAL if severity == "fail" else Severity.WARNING
            ),
            message=(
                f"管线 {pipeline_id} expectation {expectation_id} 失败: {message}"
            ),
            metrics={
                "pipeline_id": pipeline_id,
                "expectation_id": expectation_id,
                **dict(metrics or {}),
            },
        )
        self._store.save_alert(alert)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_expectation_alert",
            params={
                "alert_id": alert.alert_id,
                "pipeline_id": pipeline_id,
                "expectation_id": expectation_id,
                "run_id": run_id,
                "severity": severity,
            },
            provenance_ids=[run_id, alert.alert_id],
        )
        return alert

    def list_runs(self, tenant: str, *, limit: int = 100) -> list[QualityRun]:
        return self._store.list_runs(tenant, limit=limit)

    def get_run(self, tenant: str, run_id: str) -> QualityRun:
        run = self._store.get_run(tenant, run_id)
        if run is None:
            raise PlatformError(f"质量运行不存在: {run_id}", code="RUN_NOT_FOUND")
        return run

    # ---- 漂移 ----

    async def compute_drift(
        self,
        *,
        tenant: str,
        actor: str,
        baseline_profile_id: str,
        current_profile_id: str,
        fields: list[str] | None = None,
        methods: list[str] | None = None,
        threshold_overrides: dict[str, float] | None = None,
        alert: bool | None = None,
    ) -> dict[str, Any]:
        baseline = self.get_profile(tenant, baseline_profile_id)
        current = self.get_profile(tenant, current_profile_id)
        settings = self._rules.drift_settings()
        if methods:
            try:
                selected_methods = list(dict.fromkeys(DriftMethod(item) for item in methods))
            except ValueError as exc:
                raise PlatformError(f"未知漂移方法: {exc}", code="INVALID_PARAMETER") from exc
        else:
            selected_methods = list(settings.default_methods)
        overrides = dict(threshold_overrides or {})
        unknown_thresholds = set(overrides) - {item.value for item in DriftMethod}
        if unknown_thresholds:
            raise PlatformError(
                f"未知漂移阈值方法: {sorted(unknown_thresholds)}",
                code="INVALID_PARAMETER",
            )
        if fields:
            selected_fields = list(dict.fromkeys(fields))
            for field in selected_fields:
                if field not in baseline.fields or field not in current.fields:
                    raise PlatformError(
                        f"字段不存在于剖析结果: {field}",
                        code="FIELD_NOT_FOUND",
                    )
        else:
            selected_fields = sorted(
                set(baseline.fields) & set(current.fields)
            )
        results: list[DriftResult] = []
        for field in selected_fields:
            baseline_field = baseline.fields[field]
            current_field = current.fields[field]
            for method in selected_methods:
                computed = compute_drift(
                    baseline_field,
                    current_field,
                    method,
                    settings,
                    threshold=overrides.get(method.value),
                )
                result = DriftResult(
                    tenant=tenant,
                    baseline_profile_id=baseline_profile_id,
                    current_profile_id=current_profile_id,
                    field=field,
                    method=method,
                    statistic=float(computed["statistic"]),
                    threshold=float(computed["threshold"]),
                    drifted=bool(computed["drifted"]),
                    p_value=computed.get("p_value"),
                    details=dict(computed.get("details") or {}),
                )
                self._store.save_drift(result)
                results.append(result)
        alerts: list[QualityAlert] = []
        should_alert = settings.auto_alert if alert is None else alert
        if should_alert:
            drifted_by_field: dict[str, list[DriftResult]] = {}
            for result in results:
                if result.drifted:
                    drifted_by_field.setdefault(result.field, []).append(result)
            for field, drifted_results in drifted_by_field.items():
                methods_summary = {
                    item.method.value: {
                        "statistic": round(item.statistic, 6),
                        "threshold": item.threshold,
                        "drift_id": item.drift_id,
                    }
                    for item in drifted_results
                }
                created = QualityAlert(
                    tenant=tenant,
                    kind=AlertKind.DRIFT,
                    drift_id=drifted_results[0].drift_id,
                    field=field,
                    severity=settings.severity,
                    message=(
                        f"字段 {field} 检测到分布漂移: "
                        + ", ".join(sorted(methods_summary))
                    ),
                    metrics={
                        "field": field,
                        "methods": methods_summary,
                        "drift_ids": [item.drift_id for item in drifted_results],
                        "baseline_profile_id": baseline_profile_id,
                        "current_profile_id": current_profile_id,
                    },
                )
                self._store.save_alert(created)
                alerts.append(created)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_drift",
            params={
                "baseline_profile_id": baseline_profile_id,
                "current_profile_id": current_profile_id,
                "fields": selected_fields,
                "methods": [item.value for item in selected_methods],
                "drifted": sum(1 for item in results if item.drifted),
                "alerts": [item.alert_id for item in alerts],
            },
            provenance_ids=[baseline_profile_id, current_profile_id],
        )
        return {
            "baseline_profile_id": baseline_profile_id,
            "current_profile_id": current_profile_id,
            "results": [item.model_dump(mode="json") for item in results],
            "alerts": [item.model_dump(mode="json") for item in alerts],
        }

    def list_drift(self, tenant: str, *, limit: int = 200) -> list[DriftResult]:
        return self._store.list_drift(tenant, limit=limit)

    # ---- 告警处置 ----

    async def update_alert(
        self,
        *,
        tenant: str,
        actor: str,
        alert_id: str,
        action: str,
        note: str = "",
    ) -> QualityAlert:
        alert = self._store.get_alert(tenant, alert_id)
        if alert is None:
            raise PlatformError(f"质量告警不存在: {alert_id}", code="ALERT_NOT_FOUND")
        now = utc_now()
        if action == "ack":
            if alert.status != AlertStatus.OPEN:
                raise PlatformError(
                    f"告警当前状态为 {alert.status.value}，不能确认", code="INVALID_ALERT_TRANSITION"
                )
            updated = alert.model_copy(
                update={
                    "status": AlertStatus.ACKNOWLEDGED,
                    "acknowledged_by": actor,
                    "acknowledged_at": now,
                    "updated_at": now,
                }
            )
        elif action == "resolve":
            if alert.status == AlertStatus.RESOLVED:
                raise PlatformError(
                    "告警已处置，不能重复关闭", code="INVALID_ALERT_TRANSITION"
                )
            updates: dict[str, Any] = {
                "status": AlertStatus.RESOLVED,
                "resolved_by": actor,
                "resolved_at": now,
                "resolution_note": note,
                "updated_at": now,
            }
            if alert.status == AlertStatus.OPEN:
                updates.update({"acknowledged_by": actor, "acknowledged_at": now})
            updated = alert.model_copy(update=updates)
            if alert.block_id:
                self._store.release_blocks(
                    tenant,
                    block_id=alert.block_id,
                    released_by=actor,
                    reason=note or "告警已处置",
                )
        elif action == "reopen":
            if alert.status == AlertStatus.OPEN:
                raise PlatformError(
                    "告警已处于 open 状态", code="INVALID_ALERT_TRANSITION"
                )
            updated = alert.model_copy(
                update={
                    "status": AlertStatus.OPEN,
                    "acknowledged_by": None,
                    "acknowledged_at": None,
                    "resolved_by": None,
                    "resolved_at": None,
                    "resolution_note": "",
                    "updated_at": now,
                }
            )
        else:
            raise PlatformError(
                f"未知告警处置动作: {action}", code="INVALID_ALERT_ACTION"
            )
        self._store.save_alert(updated)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_alert_update",
            params={
                "alert_id": alert.alert_id,
                "action": action,
                "note": note[:200],
                "status": updated.status.value,
            },
            provenance_ids=[alert.alert_id],
        )
        return updated

    def list_alerts(
        self, tenant: str, *, status: str | None = None, limit: int = 200
    ) -> list[QualityAlert]:
        return self._store.list_alerts(tenant, status=status, limit=limit)

    def list_blocks(self, tenant: str) -> list[QualityBlock]:
        return self._store.list_blocks(tenant, limit=500)

    def active_blocks(self, tenant: str) -> list[QualityBlock]:
        return self._store.active_blocks(tenant)

    def matching_block(
        self,
        tenant: str,
        event: UnifiedEvent,
        blocks: list[QualityBlock] | None = None,
    ) -> QualityBlock | None:
        candidates = blocks if blocks is not None else self._store.active_blocks(tenant)
        for block in candidates:
            if block.matches(
                tenant=tenant,
                event_id=event.event_id,
                source_id=event.source_id,
                entity_type=event.entity_ref.type,
            ):
                return block
        return None

    def list_facts(self, tenant: str, *, limit: int = 200) -> list[QualityFact]:
        return self._store.list_facts(tenant, limit=limit)

    def get_quality_fact(
        self, tenant: str, fact_id: str, *, now: datetime | None = None
    ) -> QualityFact:
        record = self._store.get_fact(tenant, fact_id)
        if record is None:
            raise FactNotFoundError(fact_id)
        reference = now or datetime.now(timezone.utc)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        if reference > record.fact.valid_to:
            raise QualityFactExpiredError(fact_id)
        return record

    # ---- 治理 Agent ----

    def _candidate_assets(self, tenant: str, target: TargetSelector) -> list[AssetRecord]:
        if self._assets is None:
            return []
        assets = self._assets.list(tenant=tenant)
        if target.asset_ref:
            return [asset for asset in assets if asset.full_name == target.asset_ref]
        if target.source_id:
            matched = [
                asset for asset in assets if asset.source_ref == target.source_id
            ]
            if matched:
                return matched
        return assets

    async def agent_analyze(
        self,
        *,
        tenant: str,
        actor: str,
        target: TargetSelector,
    ) -> dict[str, Any]:
        scoped = self._scoped_target(tenant, target)
        reference = resolve_reference_time(None)
        all_entries = await self._load_entries(
            tenant, TargetSelector(tenant=tenant), reference
        )
        entries = filter_entries(all_entries, scoped)
        profile = build_profile(
            tenant=tenant,
            target=scoped,
            entries=all_entries,
            as_of=reference,
        )
        assets = self._candidate_assets(tenant, scoped)
        existing_ids = {
            rule.rule_id for rule in self._rules.list_rules(tenant=tenant)
        }
        analysis, suggestions = self._agent.analyze(
            tenant=tenant,
            target=scoped,
            entries=entries,
            profile=profile,
            assets=assets,
            existing_rule_ids=existing_ids,
        )
        for suggestion in suggestions:
            self._store.save_suggestion(suggestion)
        agent_run = AgentRun(
            run_id=analysis.run_id,
            tenant=tenant,
            kind="analyze",
            actor=actor,
            request={"target": scoped.model_dump(mode="json")},
            result=analysis.model_dump(mode="json"),
        )
        self._store.save_agent_run(agent_run)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_agent_analyze",
            params={
                "run_id": analysis.run_id,
                "target": scoped.model_dump(mode="json"),
                "pii": len(analysis.pii_detections),
                "rule_suggestions": len(analysis.rule_suggestions),
                "metadata_suggestions": len(analysis.metadata_suggestions),
            },
            provenance_ids=[analysis.run_id, *analysis.suggestion_ids],
        )
        return {
            "analysis": analysis.model_dump(mode="json"),
            "suggestions": [item.model_dump(mode="json") for item in suggestions],
        }

    def list_suggestions(
        self, tenant: str, *, status: str | None = None, kind: str | None = None
    ) -> list[AgentSuggestion]:
        return self._store.list_suggestions(tenant, status=status, kind=kind)

    def list_agent_runs(self, tenant: str, *, limit: int = 100) -> list[AgentRun]:
        return self._store.list_agent_runs(tenant, limit=limit)

    async def accept_suggestion(
        self,
        *,
        tenant: str,
        actor: str,
        suggestion_id: str,
        note: str = "",
    ) -> dict[str, Any]:
        suggestion = self._store.get_suggestion(tenant, suggestion_id)
        if suggestion is None:
            raise PlatformError(
                f"治理建议不存在: {suggestion_id}", code="SUGGESTION_NOT_FOUND"
            )
        if suggestion.status != SuggestionStatus.PENDING:
            raise PlatformError(
                f"治理建议已处于 {suggestion.status.value} 状态",
                code="INVALID_SUGGESTION_STATE",
            )
        applied: dict[str, Any] = {}
        if suggestion.kind == SuggestionKind.RULE_RECOMMENDATION:
            rule_payload = dict(suggestion.payload.get("rule") or {})
            target_data = dict(rule_payload.get("target") or {})
            if target_data.get("tenant") and target_data.get("tenant") != tenant:
                raise PermissionDeniedError("禁止采纳跨租户规则建议")
            target_data["tenant"] = tenant
            rule_payload["target"] = target_data
            rule_payload["source"] = RuleSource.AGENT.value
            rule_payload["source_suggestion_id"] = suggestion.suggestion_id
            rule_payload["created_by"] = actor
            try:
                rule = QualityRule.model_validate(rule_payload)
            except ValidationError as exc:
                raise ContractViolationError(f"建议规则校验失败: {exc}") from exc
            saved = self._rules.upsert_rule(rule, actor=actor)
            applied = {"rule": saved.model_dump(mode="json")}
        elif suggestion.kind == SuggestionKind.PII_DETECTION:
            asset_ref = suggestion.payload.get("asset_ref") or suggestion.target.asset_ref
            tag = str(suggestion.payload.get("suggested_tag") or "pii")
            updated_asset: AssetRecord | None = None
            if asset_ref and self._assets is not None:
                asset = self._assets.get(asset_ref, tenant=tenant)
                if asset is not None:
                    if tag not in asset.tags:
                        asset = asset.model_copy(
                            update={"tags": [*asset.tags, tag]}
                        )
                        self._assets.register(asset, tenant=tenant)
                    updated_asset = asset
            asset_document = (
                updated_asset.model_dump(mode="json") if updated_asset else None
            )
            if asset_document is not None and updated_asset is not None:
                asset_document["full_name"] = updated_asset.full_name
            applied = {
                "asset_ref": asset_ref,
                "tag": tag,
                "asset": asset_document,
            }
        elif suggestion.kind == SuggestionKind.METADATA_COMPLETION:
            asset_ref = str(suggestion.payload.get("asset_ref") or "")
            if not asset_ref or self._assets is None:
                raise PlatformError(
                    "元数据补齐建议缺少资产引用", code="ASSET_NOT_FOUND"
                )
            asset = self._assets.get(asset_ref, tenant=tenant)
            if asset is None:
                raise PlatformError(
                    f"资产不存在: {asset_ref}", code="ASSET_NOT_FOUND"
                )
            add_tags = [
                str(tag)
                for tag in (suggestion.payload.get("add_tags") or [])
                if str(tag) not in asset.tags
            ]
            add_fields = {
                str(key): str(value)
                for key, value in (suggestion.payload.get("add_fields") or {}).items()
                if str(key) not in asset.fields
            }
            asset = asset.model_copy(
                update={
                    "tags": [*asset.tags, *add_tags],
                    "fields": {**asset.fields, **add_fields},
                }
            )
            self._assets.register(asset, tenant=tenant)
            asset_document = asset.model_dump(mode="json")
            asset_document["full_name"] = asset.full_name
            applied = {"asset": asset_document}
        now = utc_now()
        updated = suggestion.model_copy(
            update={
                "status": SuggestionStatus.ACCEPTED,
                "decided_at": now,
                "decided_by": actor,
                "decision_note": note,
            }
        )
        self._store.save_suggestion(updated)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_suggestion_accept",
            params={
                "suggestion_id": suggestion.suggestion_id,
                "kind": suggestion.kind.value,
                "note": note[:200],
                "applied": _summarize_applied(applied),
            },
            provenance_ids=[suggestion.suggestion_id],
        )
        return {"suggestion": updated.model_dump(mode="json"), "applied": applied}

    async def reject_suggestion(
        self,
        *,
        tenant: str,
        actor: str,
        suggestion_id: str,
        note: str = "",
    ) -> dict[str, Any]:
        suggestion = self._store.get_suggestion(tenant, suggestion_id)
        if suggestion is None:
            raise PlatformError(
                f"治理建议不存在: {suggestion_id}", code="SUGGESTION_NOT_FOUND"
            )
        if suggestion.status != SuggestionStatus.PENDING:
            raise PlatformError(
                f"治理建议已处于 {suggestion.status.value} 状态",
                code="INVALID_SUGGESTION_STATE",
            )
        updated = suggestion.model_copy(
            update={
                "status": SuggestionStatus.REJECTED,
                "decided_at": utc_now(),
                "decided_by": actor,
                "decision_note": note,
            }
        )
        self._store.save_suggestion(updated)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_suggestion_reject",
            params={
                "suggestion_id": suggestion.suggestion_id,
                "kind": suggestion.kind.value,
                "note": note[:200],
            },
            provenance_ids=[suggestion.suggestion_id],
        )
        return {"suggestion": updated.model_dump(mode="json"), "applied": None}

    async def diagnose(
        self,
        *,
        tenant: str,
        actor: str,
        alert_id: str | None = None,
        run_id: str | None = None,
    ) -> RootCauseDiagnosis:
        if not alert_id and not run_id:
            raise PlatformError(
                "必须提供 alert_id 或 run_id", code="INVALID_PARAMETER"
            )
        alerts = self._store.list_alerts(tenant, limit=1000)
        alert: QualityAlert | None = None
        run_ref: str | None = None
        rules = self._rules.list_rules(tenant=tenant)
        if alert_id:
            alert = next((item for item in alerts if item.alert_id == alert_id), None)
            if alert is None:
                raise PlatformError(
                    f"质量告警不存在: {alert_id}", code="ALERT_NOT_FOUND"
                )
        if alert is None and run_id:
            run = self.get_run(tenant, run_id)
            run_ref = run.run_id
            linked = [item for item in alerts if item.run_id == run.run_id]
            if linked:
                alert = linked[0]
            else:
                failed = next(
                    (item for item in run.results if item.status == "failed"), None
                )
                if failed is None:
                    raise PlatformError(
                        f"运行 {run_id} 没有失败规则可供诊断",
                        code="RUN_NOT_FOUND",
                    )
                rule = next(
                    (item for item in rules if item.rule_id == failed.rule_id), None
                )
                alert = QualityAlert(
                    tenant=tenant,
                    kind=AlertKind.RULE_VIOLATION,
                    rule_id=failed.rule_id,
                    run_id=run.run_id,
                    field=failed.field,
                    severity=rule.severity if rule else "warning",
                    message=failed.message,
                    metrics=dict(failed.metrics),
                )
        assert alert is not None
        related_alerts = [
            item
            for item in alerts
            if item.alert_id != alert.alert_id
            and (
                item.kind == alert.kind
                or (alert.field is not None and item.field == alert.field)
                or (alert.rule_id is not None and item.rule_id == alert.rule_id)
            )
        ]
        drifts = [
            item.model_dump(mode="json")
            for item in self._store.list_drift(tenant, limit=200)
        ]
        diagnosis = self._agent.diagnose(
            tenant=tenant,
            alert=alert,
            related_alerts=related_alerts,
            related_drifts=drifts,
            rules=rules,
        )
        if run_ref:
            diagnosis = diagnosis.model_copy(update={"run_id_ref": run_ref})
        saved = AgentRun(
            run_id=diagnosis.run_id,
            tenant=tenant,
            kind="diagnose",
            actor=actor,
            request={"alert_id": alert_id, "run_id": run_id},
            result=diagnosis.model_dump(mode="json"),
        )
        self._store.save_agent_run(saved)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="quality_agent_diagnose",
            params={
                "run_id": diagnosis.run_id,
                "alert_id": diagnosis.alert_id,
                "run_id_ref": diagnosis.run_id_ref,
                "root_cause": diagnosis.root_cause[:200],
            },
            provenance_ids=[diagnosis.run_id],
        )
        return diagnosis

    def status(self, tenant: str) -> dict[str, Any]:
        rules = self._rules.list_rules(tenant=tenant)
        alerts = self._store.list_alerts(tenant, limit=1000)
        return {
            "tenant": tenant,
            "rules": len(rules),
            "rules_enabled": sum(1 for rule in rules if rule.enabled),
            "runs": len(self._store.list_runs(tenant, limit=1000)),
            "profiles": len(self._store.list_profiles(tenant, limit=1000)),
            "drift_results": len(self._store.list_drift(tenant, limit=1000)),
            "alerts_open": sum(
                1 for alert in alerts if alert.status == AlertStatus.OPEN
            ),
            "alerts_acknowledged": sum(
                1 for alert in alerts if alert.status == AlertStatus.ACKNOWLEDGED
            ),
            "alerts_resolved": sum(
                1 for alert in alerts if alert.status == AlertStatus.RESOLVED
            ),
            "active_blocks": len(self._store.active_blocks(tenant)),
            "quality_facts": len(self._store.list_facts(tenant, limit=1000)),
            "pending_suggestions": len(
                self._store.list_suggestions(tenant, status="pending")
            ),
        }


def _summarize_applied(applied: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key, value in applied.items():
        if key == "asset" and isinstance(value, dict):
            summary[key] = value.get("full_name")
        elif key == "rule" and isinstance(value, dict):
            summary[key] = {
                "rule_id": value.get("rule_id"),
                "version": value.get("version"),
            }
        else:
            summary[key] = value
    return summary
