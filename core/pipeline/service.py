"""管线域服务：连接器/管线定义管理、分层执行与物化、DAG 调度、expectations 告警联动与 Bundle。"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.errors import ContractViolationError, PlatformError
from core.infra import env_keys
from core.infra.paths import default_data_dir
from core.pipeline.bundle import (
    build_bundle_document,
    verify_bundle_document,
)
from core.pipeline.connectors import fetch_connector_records
from core.pipeline.dag import dependency_closure
from core.pipeline.engine import execute_pipeline
from core.pipeline.models import (
    BundleDocument,
    ConnectorDefinition,
    DagRun,
    DagStep,
    ExpectationSeverity,
    LayerType,
    PipelineDefinition,
    PipelineRun,
    RunStatus,
    ScheduleState,
    TableInfo,
    TriggerType,
    utc_now,
)
from core.pipeline.schedule import cron_matches, next_run_after, resolve_timezone
from core.pipeline.store import PipelineRuntimeStore
from core.pipeline.stores import ConnectorStore, PipelineStore


def _resolve_input_root() -> Path:
    override = os.getenv(env_keys.PIPELINE_INPUT_DIR)
    if override:
        return Path(override)
    return default_data_dir() / "pipeline_inputs"


def _to_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class PipelineService:
    def __init__(
        self,
        *,
        audit: Any,
        quality: Any | None = None,
        connector_store: ConnectorStore | None = None,
        pipeline_store: PipelineStore | None = None,
        runtime_store: PipelineRuntimeStore | None = None,
        volume_store: Any | None = None,
        http_transport: Any | None = None,
        input_root: str | Path | None = None,
        bundle_dir: str | Path | None = None,
    ) -> None:
        self._audit = audit
        self._quality = quality
        self._connectors = connector_store or ConnectorStore()
        self._pipelines = pipeline_store or PipelineStore()
        self._runtime = runtime_store or PipelineRuntimeStore()
        self._volumes = volume_store
        self._http_transport = http_transport
        self._input_root = (
            Path(input_root) if input_root is not None else _resolve_input_root()
        )
        self._bundle_dir = (
            Path(bundle_dir)
            if bundle_dir is not None
            else default_data_dir() / "bundles"
        )

    @property
    def connector_store(self) -> ConnectorStore:
        return self._connectors

    @property
    def pipeline_store(self) -> PipelineStore:
        return self._pipelines

    @property
    def runtime_store(self) -> PipelineRuntimeStore:
        return self._runtime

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

    # ---- 连接器 ----

    def list_connectors(self, tenant: str) -> dict[str, Any]:
        document = self._connectors.load_document()
        return {
            "version": document.version,
            "connectors": [item.model_dump(mode="json") for item in document.connectors],
        }

    def get_connector(self, connector_id: str) -> ConnectorDefinition | None:
        return self._connectors.get_connector(connector_id)

    async def upsert_connector(
        self,
        connector: ConnectorDefinition,
        *,
        tenant: str,
        actor: str,
    ) -> ConnectorDefinition:
        stored = self._connectors.upsert_connector(connector, actor=actor)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="connector_upsert",
            params={
                "connector_id": stored.connector_id,
                "type": stored.type.value,
                "revision": stored.revision,
            },
            provenance_ids=[stored.connector_id],
        )
        return stored

    async def delete_connector(
        self, connector_id: str, *, tenant: str, actor: str
    ) -> None:
        if self._connectors.get_connector(connector_id) is None:
            raise PlatformError(
                f"连接器不存在: {connector_id}", code="CONNECTOR_NOT_FOUND"
            )
        users = [
            pipeline.pipeline_id
            for pipeline in self._pipelines.list_pipelines()
            if pipeline.source_connector == connector_id
        ]
        if users:
            raise PlatformError(
                f"连接器 {connector_id} 仍被管线使用，禁止删除: {', '.join(sorted(users))}",
                code="CONNECTOR_IN_USE",
            )
        self._connectors.delete_connector(connector_id)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="connector_delete",
            params={"connector_id": connector_id},
            provenance_ids=[connector_id],
        )

    async def test_connector(
        self, connector_id: str, *, tenant: str, actor: str
    ) -> dict[str, Any]:
        connector = self._connectors.get_connector(connector_id)
        if connector is None:
            raise PlatformError(
                f"连接器不存在: {connector_id}", code="CONNECTOR_NOT_FOUND"
            )
        try:
            records = await fetch_connector_records(
                connector,
                tenant=tenant,
                volume_store=self._volumes,
                input_root=self._input_root,
                http_transport=self._http_transport,
            )
        except PlatformError as exc:
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="connector_test",
                params={"connector_id": connector_id, "type": connector.type.value},
                decision="deny",
                reason=exc.message,
                provenance_ids=[connector_id],
            )
            raise
        fields: list[str] = []
        seen: set[str] = set()
        for record in records[:20]:
            for key in record:
                if key not in seen:
                    seen.add(key)
                    fields.append(key)
        result = {
            "connector_id": connector_id,
            "type": connector.type.value,
            "ok": True,
            "record_count": len(records),
            "fields": sorted(fields),
        }
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="connector_test",
            params={
                "connector_id": connector_id,
                "type": connector.type.value,
                "record_count": len(records),
            },
            provenance_ids=[connector_id],
        )
        return result

    # ---- 管线定义 ----

    def list_pipelines(self, tenant: str) -> dict[str, Any]:
        document = self._pipelines.load_document()
        return {
            "version": document.version,
            "pipelines": [item.model_dump(mode="json") for item in document.pipelines],
        }

    def get_pipeline_definition(self, pipeline_id: str) -> PipelineDefinition:
        pipeline = self._pipelines.get_pipeline(pipeline_id)
        if pipeline is None:
            raise PlatformError(
                f"管线不存在: {pipeline_id}", code="PIPELINE_NOT_FOUND"
            )
        return pipeline

    async def upsert_pipeline(
        self, pipeline: PipelineDefinition, *, tenant: str, actor: str
    ) -> PipelineDefinition:
        if self._connectors.get_connector(pipeline.source_connector) is None:
            raise PlatformError(
                f"连接器不存在: {pipeline.source_connector}", code="CONNECTOR_NOT_FOUND"
            )
        stored = self._pipelines.upsert_pipeline(pipeline, actor=actor)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="pipeline_upsert",
            params={
                "pipeline_id": stored.pipeline_id,
                "version": stored.version,
                "source_connector": stored.source_connector,
                "layers": [layer.layer_id for layer in stored.layers],
                "depends_on": stored.depends_on,
            },
            provenance_ids=[stored.pipeline_id],
        )
        return stored

    async def delete_pipeline(
        self, pipeline_id: str, *, tenant: str, actor: str
    ) -> None:
        if self._pipelines.get_pipeline(pipeline_id) is None:
            raise PlatformError(
                f"管线不存在: {pipeline_id}", code="PIPELINE_NOT_FOUND"
            )
        try:
            deleted = self._pipelines.delete_pipeline(pipeline_id)
        except ContractViolationError as exc:
            raise PlatformError(exc.message, code="PIPELINE_IN_USE") from exc
        if not deleted:
            raise PlatformError(
                f"管线不存在: {pipeline_id}", code="PIPELINE_NOT_FOUND"
            )
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="pipeline_delete",
            params={"pipeline_id": pipeline_id},
            provenance_ids=[pipeline_id],
        )

    # ---- 执行与物化 ----

    async def _execute_pipeline_run(
        self,
        definition: PipelineDefinition,
        *,
        tenant: str,
        actor: str,
        trigger: TriggerType,
        logical_date: datetime | None,
        idempotency_key: str | None,
    ) -> PipelineRun:
        existing = self._runtime.find_idempotent_run(
            tenant, definition.pipeline_id, idempotency_key
        ) if idempotency_key else None
        if existing is not None:
            return existing
        started_at = utc_now()
        run = PipelineRun(
            tenant=tenant,
            pipeline_id=definition.pipeline_id,
            pipeline_version=definition.version,
            status=RunStatus.RUNNING,
            trigger=trigger,
            logical_date=logical_date,
            idempotency_key=idempotency_key,
            triggered_by=actor,
            started_at=started_at,
        )
        connector = self._connectors.get_connector(definition.source_connector)
        if connector is None:
            failed = run.model_copy(
                update={
                    "status": RunStatus.FAILED,
                    "finished_at": utc_now(),
                    "error": f"连接器不存在: {definition.source_connector}",
                }
            )
            self._runtime.save_run(failed)
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="pipeline_run",
                params={
                    "pipeline_id": definition.pipeline_id,
                    "run_id": failed.run_id,
                    "status": failed.status.value,
                },
                decision="deny",
                reason=failed.error or "",
                provenance_ids=[failed.run_id],
            )
            return failed

        try:
            records = await fetch_connector_records(
                connector,
                tenant=tenant,
                volume_store=self._volumes,
                input_root=self._input_root,
                http_transport=self._http_transport,
            )
            outcome = execute_pipeline(
                definition,
                records,
                logical_date=logical_date,
                executed_at=started_at,
            )
        except (PlatformError, ContractViolationError) as exc:
            message = getattr(exc, "message", str(exc))
            failed = run.model_copy(
                update={
                    "status": RunStatus.FAILED,
                    "finished_at": utc_now(),
                    "error": message,
                }
            )
            self._runtime.save_run(failed)
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="pipeline_run",
                params={
                    "pipeline_id": definition.pipeline_id,
                    "run_id": failed.run_id,
                    "status": failed.status.value,
                    "error": message,
                },
                decision="deny",
                reason=message,
                provenance_ids=[failed.run_id],
            )
            return failed

        failed_expectations = [
            item for item in outcome.expectations if item.status == "failed"
        ]
        blocking_failures = [
            item
            for item in failed_expectations
            if item.severity == ExpectationSeverity.FAIL
        ]
        warnings = [
            f"expectation {item.expectation_id} 告警: {item.message}"
            for item in failed_expectations
            if item.severity == ExpectationSeverity.WARN
        ]
        alert_ids: list[str] = []
        if self._quality is not None:
            for item in failed_expectations:
                alert = await self._quality.record_expectation_alert(
                    tenant=tenant,
                    actor=actor,
                    pipeline_id=definition.pipeline_id,
                    run_id=run.run_id,
                    expectation_id=item.expectation_id,
                    message=item.message,
                    severity=item.severity.value,
                    metrics={
                        "layer_id": item.layer_id,
                        "type": item.type.value,
                        "observed": item.observed,
                    },
                )
                alert_ids.append(alert.alert_id)

        finished_at = utc_now()
        if blocking_failures:
            error_message = "; ".join(
                f"{item.expectation_id}: {item.message}" for item in blocking_failures
            )
            failed = run.model_copy(
                update={
                    "status": RunStatus.FAILED,
                    "finished_at": finished_at,
                    "layers": outcome.layer_results,
                    "expectations": outcome.expectations,
                    "warnings": warnings,
                    "error": error_message,
                    "alert_ids": alert_ids,
                    "summary": {
                        "source_rows": len(records),
                        "layers": len(outcome.layer_results),
                        "expectations": len(outcome.expectations),
                        "failed_expectations": len(failed_expectations),
                        "materialized": False,
                    },
                }
            )
            self._runtime.save_run(failed)
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="pipeline_run",
                params={
                    "pipeline_id": definition.pipeline_id,
                    "run_id": failed.run_id,
                    "status": failed.status.value,
                    "failed_expectations": [
                        item.expectation_id for item in blocking_failures
                    ],
                },
                decision="deny",
                reason=error_message,
                provenance_ids=[run.run_id, *alert_ids],
            )
            return failed

        tables_payload = [
            {
                "layer_id": layer.layer_id,
                "layer": layer.layer.value,
                "rows": layer.rows,
            }
            for layer in outcome.layers
        ]
        self._runtime.replace_pipeline_tables(
            tenant=tenant,
            pipeline_id=definition.pipeline_id,
            pipeline_version=definition.version,
            run_id=run.run_id,
            tables=tables_payload,
            updated_at=finished_at,
        )
        succeeded = run.model_copy(
            update={
                "status": RunStatus.SUCCEEDED,
                "finished_at": finished_at,
                "layers": outcome.layer_results,
                "expectations": outcome.expectations,
                "warnings": warnings,
                "alert_ids": alert_ids,
                "tables": {
                    layer.layer_id: layer.output_rows for layer in outcome.layers
                },
                "summary": {
                    "source_rows": len(records),
                    "layers": len(outcome.layer_results),
                    "expectations": len(outcome.expectations),
                    "failed_expectations": len(failed_expectations),
                    "materialized": True,
                },
            }
        )
        self._runtime.save_run(succeeded)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="pipeline_run",
            params={
                "pipeline_id": definition.pipeline_id,
                "run_id": succeeded.run_id,
                "status": succeeded.status.value,
                "tables": succeeded.tables,
            },
            provenance_ids=[succeeded.run_id, *alert_ids],
        )
        return succeeded

    async def run_pipeline(
        self,
        pipeline_id: str,
        *,
        tenant: str,
        actor: str,
        logical_date: datetime | None = None,
        idempotency_key: str | None = None,
        trigger: TriggerType = TriggerType.MANUAL,
    ) -> PipelineRun:
        definition = self.get_pipeline_definition(pipeline_id)
        if not definition.enabled:
            raise PlatformError(
                f"管线已禁用: {pipeline_id}", code="PIPELINE_DISABLED"
            )
        logical = _to_utc(logical_date)
        key = idempotency_key
        if key is None and logical is not None:
            key = f"{definition.pipeline_id}@{logical.isoformat()}"
        return await self._execute_pipeline_run(
            definition,
            tenant=tenant,
            actor=actor,
            trigger=trigger,
            logical_date=logical,
            idempotency_key=key,
        )

    def list_runs(
        self, tenant: str, *, pipeline_id: str | None = None, limit: int = 100
    ) -> list[PipelineRun]:
        return self._runtime.list_runs(tenant, pipeline_id=pipeline_id, limit=limit)

    def get_run(self, tenant: str, run_id: str) -> PipelineRun:
        run = self._runtime.get_run(tenant, run_id)
        if run is None:
            raise PlatformError(f"管线运行不存在: {run_id}", code="RUN_NOT_FOUND")
        return run

    # ---- DAG 执行 ----

    async def run_dag(
        self,
        *,
        tenant: str,
        actor: str,
        pipeline_ids: list[str] | None = None,
        logical_date: datetime | None = None,
        trigger: TriggerType = TriggerType.MANUAL,
    ) -> DagRun:
        document = self._pipelines.load_document()
        definitions = {pipeline.pipeline_id: pipeline for pipeline in document.pipelines}
        if pipeline_ids is None:
            requested = sorted(
                pipeline.pipeline_id
                for pipeline in document.pipelines
                if pipeline.enabled
            )
        else:
            requested = list(pipeline_ids)
        order = dependency_closure(document, requested) if requested else []
        for pipeline_id in order:
            if not definitions[pipeline_id].enabled:
                raise PlatformError(
                    f"管线已禁用: {pipeline_id}", code="PIPELINE_DISABLED"
                )
        logical = _to_utc(logical_date)
        dag_run = DagRun(
            tenant=tenant,
            status=RunStatus.RUNNING,
            trigger=trigger,
            logical_date=logical,
            triggered_by=actor,
            started_at=utc_now(),
            requested=requested,
        )
        step_statuses: dict[str, RunStatus] = {}
        steps: list[DagStep] = []
        for pipeline_id in order:
            definition = definitions[pipeline_id]
            blocked_by = [
                dependency
                for dependency in definition.depends_on
                if step_statuses.get(dependency) != RunStatus.SUCCEEDED
            ]
            if blocked_by:
                step = DagStep(
                    pipeline_id=pipeline_id,
                    status=RunStatus.SKIPPED,
                    blocked_by=blocked_by,
                    error="上游管线未成功，跳过执行",
                )
                step_statuses[pipeline_id] = RunStatus.SKIPPED
                steps.append(step)
                continue
            idempotency_key = (
                f"{pipeline_id}@{logical.isoformat()}" if logical is not None else None
            )
            run = await self._execute_pipeline_run(
                definition,
                tenant=tenant,
                actor=actor,
                trigger=trigger,
                logical_date=logical,
                idempotency_key=idempotency_key,
            )
            step_statuses[pipeline_id] = run.status
            steps.append(
                DagStep(
                    pipeline_id=pipeline_id,
                    status=run.status,
                    run_id=run.run_id,
                    error=run.error,
                )
            )
        any_failed = any(step.status == RunStatus.FAILED for step in steps)
        any_skipped = any(step.status == RunStatus.SKIPPED for step in steps)
        final_status = (
            RunStatus.FAILED
            if any_failed or any_skipped
            else RunStatus.SUCCEEDED
        )
        finished = dag_run.model_copy(
            update={
                "status": final_status,
                "finished_at": utc_now(),
                "steps": steps,
                "summary": {
                    "steps": len(steps),
                    "succeeded": sum(
                        1 for step in steps if step.status == RunStatus.SUCCEEDED
                    ),
                    "failed": sum(
                        1 for step in steps if step.status == RunStatus.FAILED
                    ),
                    "skipped": sum(
                        1 for step in steps if step.status == RunStatus.SKIPPED
                    ),
                },
            }
        )
        self._runtime.save_dag_run(finished)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="pipeline_dag_run",
            params={
                "dag_run_id": finished.dag_run_id,
                "requested": requested,
                "status": finished.status.value,
                "summary": finished.summary,
            },
            decision="allow" if final_status == RunStatus.SUCCEEDED else "deny",
            reason="" if final_status == RunStatus.SUCCEEDED else "存在失败或跳过的管线",
            provenance_ids=[finished.dag_run_id],
        )
        return finished

    def list_dag_runs(self, tenant: str, *, limit: int = 100) -> list[DagRun]:
        return self._runtime.list_dag_runs(tenant, limit=limit)

    def get_dag_run(self, tenant: str, dag_run_id: str) -> DagRun:
        run = self._runtime.get_dag_run(tenant, dag_run_id)
        if run is None:
            raise PlatformError(
                f"DAG 运行不存在: {dag_run_id}", code="RUN_NOT_FOUND"
            )
        return run

    # ---- 调度器 ----

    async def scheduler_tick(
        self, *, tenant: str, actor: str, now: datetime | None = None
    ) -> dict[str, Any]:
        moment = _to_utc(now) or utc_now()
        assert moment is not None
        due: list[tuple[str, datetime]] = []
        for pipeline in self._pipelines.list_pipelines():
            schedule = pipeline.schedule
            if not pipeline.enabled or schedule is None or not schedule.enabled:
                continue
            zone = resolve_timezone(schedule.timezone)
            local_slot = moment.astimezone(zone).replace(second=0, microsecond=0)
            if not cron_matches(schedule.cron, local_slot):
                continue
            state = self._runtime.get_schedule_state(tenant, pipeline.pipeline_id)
            if state is not None and state.last_slot is not None:
                if state.last_slot.astimezone(zone) >= local_slot:
                    continue
            due.append((pipeline.pipeline_id, local_slot))
        due.sort(key=lambda item: item[0])
        dag_run: DagRun | None = None
        if due:
            dag_run = await self.run_dag(
                tenant=tenant,
                actor=actor,
                pipeline_ids=[item[0] for item in due],
                logical_date=moment,
                trigger=TriggerType.SCHEDULED,
            )
            for pipeline_id, local_slot in due:
                self._runtime.save_schedule_state(
                    ScheduleState(
                        tenant=tenant,
                        pipeline_id=pipeline_id,
                        last_slot=local_slot,
                        updated_at=utc_now(),
                    )
                )
        result = {
            "tenant": tenant,
            "slot": moment.replace(second=0, microsecond=0).isoformat(),
            "due": [item[0] for item in due],
            "dag_run": dag_run.model_dump(mode="json") if dag_run else None,
            "executed": len(dag_run.steps) if dag_run else 0,
        }
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="pipeline_scheduler_tick",
            params={
                "slot": result["slot"],
                "due": result["due"],
                "dag_run_id": dag_run.dag_run_id if dag_run else None,
                "status": dag_run.status.value if dag_run else "idle",
            },
            provenance_ids=[dag_run.dag_run_id] if dag_run else [],
        )
        return result

    def scheduler_status(
        self, tenant: str, *, now: datetime | None = None
    ) -> dict[str, Any]:
        moment = _to_utc(now) or utc_now()
        assert moment is not None
        states = {
            state.pipeline_id: state
            for state in self._runtime.list_schedule_states(tenant)
        }
        schedules: list[dict[str, Any]] = []
        for pipeline in self._pipelines.list_pipelines():
            schedule = pipeline.schedule
            if schedule is None:
                continue
            zone = resolve_timezone(schedule.timezone)
            local_now = moment.astimezone(zone)
            next_run = (
                next_run_after(schedule.cron, local_now).isoformat()
                if pipeline.enabled and schedule.enabled
                else None
            )
            state = states.get(pipeline.pipeline_id)
            schedules.append(
                {
                    "pipeline_id": pipeline.pipeline_id,
                    "cron": schedule.cron,
                    "timezone": schedule.timezone,
                    "enabled": pipeline.enabled and schedule.enabled,
                    "next_run_at": next_run,
                    "last_slot": (
                        state.last_slot.isoformat()
                        if state and state.last_slot
                        else None
                    ),
                }
            )
        return {
            "tenant": tenant,
            "now": moment.isoformat(),
            "schedules": schedules,
        }

    # ---- 物化表 ----

    def list_tables(self, tenant: str) -> list[TableInfo]:
        return self._runtime.list_tables(tenant)

    def get_table(
        self,
        tenant: str,
        pipeline_id: str,
        layer_id: str,
        *,
        limit: int = 1000,
    ) -> dict[str, Any]:
        info = self._runtime.get_table_info(tenant, pipeline_id, layer_id)
        if info is None:
            raise PlatformError(
                f"物化表不存在: {pipeline_id}/{layer_id}", code="TABLE_NOT_FOUND"
            )
        return {
            "table": info.model_dump(mode="json"),
            "rows": self._runtime.get_table_rows(
                tenant, pipeline_id, layer_id, limit=limit
            ),
        }

    # ---- CI/CD Bundle ----

    async def create_bundle(
        self,
        *,
        tenant: str,
        actor: str,
        label: str = "",
        version: str = "1.0.0",
    ) -> BundleDocument:
        connectors_document = self._connectors.load_document().model_dump(mode="json")
        pipelines_document = self._pipelines.load_document().model_dump(mode="json")
        quality_document: dict[str, Any] | None = None
        if self._quality is not None:
            quality_document = self._quality.rule_store.load_document().model_dump(
                mode="json"
            )
        bundle = build_bundle_document(
            tenant=tenant,
            actor=actor,
            label=label,
            version=version,
            connectors_document=connectors_document,
            pipelines_document=pipelines_document,
            quality_rules_document=quality_document,
        )
        self._bundle_dir.mkdir(parents=True, exist_ok=True)
        target = self._bundle_dir / f"{bundle.bundle_id}.json"
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(
            bundle.model_dump_json(indent=2), encoding="utf-8"
        )
        os.replace(temporary, target)
        self._runtime.save_bundle(bundle)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="bundle_create",
            params={
                "bundle_id": bundle.bundle_id,
                "label": label,
                "version": version,
                "checksum": bundle.manifest.checksum,
                "artifact_counts": bundle.manifest.artifact_counts,
            },
            provenance_ids=[bundle.bundle_id],
        )
        return bundle

    def list_bundles(self, tenant: str, *, limit: int = 100) -> list[BundleDocument]:
        return self._runtime.list_bundles(tenant, limit=limit)

    def get_bundle(self, tenant: str, bundle_id: str) -> BundleDocument:
        bundle = self._runtime.get_bundle(tenant, bundle_id)
        if bundle is None:
            raise PlatformError(
                f"Bundle 不存在: {bundle_id}", code="BUNDLE_NOT_FOUND"
            )
        return bundle

    async def verify_bundle(
        self, bundle_id: str, *, tenant: str, actor: str
    ) -> dict[str, Any]:
        bundle = self.get_bundle(tenant, bundle_id)
        result = verify_bundle_document(bundle)
        result["bundle_id"] = bundle.bundle_id
        result["file_path"] = str(self._bundle_dir / f"{bundle.bundle_id}.json")
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="bundle_verify",
            params={
                "bundle_id": bundle.bundle_id,
                "valid": result["valid"],
                "checksum": result.get("actual_checksum"),
            },
            decision="allow" if result["valid"] else "deny",
            reason="" if result["valid"] else "; ".join(result["issues"]),
            provenance_ids=[bundle.bundle_id],
        )
        return result

    # ---- 概览 ----

    def status(self, tenant: str) -> dict[str, Any]:
        pipelines = self._pipelines.list_pipelines()
        connectors = self._connectors.list_connectors()
        runs = self._runtime.list_runs(tenant, limit=100)
        dag_runs = self._runtime.list_dag_runs(tenant, limit=100)
        tables = self._runtime.list_tables(tenant)
        bundles = self._runtime.list_bundles(tenant, limit=100)
        layer_counts = {layer.value: 0 for layer in LayerType}
        for pipeline in pipelines:
            for layer in pipeline.layers:
                layer_counts[layer.layer.value] = layer_counts.get(layer.layer.value, 0) + 1
        return {
            "tenant": tenant,
            "pipelines": len(pipelines),
            "enabled_pipelines": sum(1 for pipeline in pipelines if pipeline.enabled),
            "connectors": len(connectors),
            "tables": len(tables),
            "runs": len(runs),
            "dag_runs": len(dag_runs),
            "bundles": len(bundles),
            "layer_counts": layer_counts,
            "last_run": runs[0].model_dump(mode="json") if runs else None,
            "last_dag_run": dag_runs[0].model_dump(mode="json") if dag_runs else None,
        }
