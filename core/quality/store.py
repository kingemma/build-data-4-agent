"""质量域持久化：SQLite 存放运行、剖析、漂移、告警、阻断、质量 fact 与治理 Agent 记录。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.infra.paths import default_data_dir
from core.quality.models import (
    AgentRun,
    AgentSuggestion,
    QualityAlert,
    QualityBlock,
    QualityFact,
    QualityProfile,
    QualityRun,
    DriftResult,
    utc_now,
)


class QualityStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else default_data_dir() / "quality.db"
        self._initialized = False

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path)
        connection.row_factory = sqlite3.Row
        return connection

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS quality_runs (
                    run_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_runs_tenant ON quality_runs (tenant, created_at);

                CREATE TABLE IF NOT EXISTS quality_profiles (
                    profile_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_profiles_tenant ON quality_profiles (tenant, created_at);

                CREATE TABLE IF NOT EXISTS quality_drift (
                    drift_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_drift_tenant ON quality_drift (tenant, created_at);

                CREATE TABLE IF NOT EXISTS quality_alerts (
                    alert_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_alerts_tenant ON quality_alerts (tenant, created_at);

                CREATE TABLE IF NOT EXISTS quality_blocks (
                    block_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_blocks_tenant ON quality_blocks (tenant, active);

                CREATE TABLE IF NOT EXISTS quality_facts (
                    fact_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_facts_tenant ON quality_facts (tenant, created_at);

                CREATE TABLE IF NOT EXISTS quality_suggestions (
                    suggestion_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_suggestions_tenant ON quality_suggestions (tenant, created_at);

                CREATE TABLE IF NOT EXISTS agent_runs (
                    run_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_agent_runs_tenant ON agent_runs (tenant, created_at);
                """
            )
        self._initialized = True

    # ---- 通用文档读写 ----

    def _insert_document(self, table: str, key_column: str, key: str, tenant: str, document: dict[str, Any], *, created_at: str) -> None:
        self._ensure_initialized()
        with self._connect() as connection:
            if table == "quality_blocks":
                connection.execute(
                    "INSERT OR REPLACE INTO quality_blocks (block_id, tenant, active, created_at, document) VALUES (?, ?, ?, ?, ?)",
                    (
                        key,
                        tenant,
                        1 if document.get("active") else 0,
                        created_at,
                        json.dumps(document, ensure_ascii=False),
                    ),
                )
                return
            connection.execute(
                f"INSERT OR REPLACE INTO {table} ({key_column}, tenant, created_at, document) VALUES (?, ?, ?, ?)",
                (key, tenant, created_at, json.dumps(document, ensure_ascii=False)),
            )

    def _list_documents(
        self,
        table: str,
        tenant: str,
        *,
        limit: int = 200,
        where: str = "",
        params: tuple[Any, ...] = (),
    ) -> list[dict[str, Any]]:
        self._ensure_initialized()
        query = f"SELECT document FROM {table} WHERE tenant = ? {where} ORDER BY created_at DESC, rowid DESC LIMIT ?"
        with self._connect() as connection:
            rows = connection.execute(query, (tenant, *params, limit)).fetchall()
        return [json.loads(row["document"]) for row in rows]

    def _get_document(self, table: str, key_column: str, key: str, tenant: str) -> dict[str, Any] | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT document FROM {table} WHERE {key_column} = ? AND tenant = ?",
                (key, tenant),
            ).fetchone()
        return json.loads(row["document"]) if row else None

    # ---- 运行 ----

    def save_run(self, run: QualityRun) -> QualityRun:
        self._insert_document(
            "quality_runs", "run_id", run.run_id, run.tenant,
            run.model_dump(mode="json"), created_at=run.started_at.isoformat(),
        )
        return run

    def get_run(self, tenant: str, run_id: str) -> QualityRun | None:
        raw = self._get_document("quality_runs", "run_id", run_id, tenant)
        return QualityRun.model_validate(raw) if raw else None

    def list_runs(self, tenant: str, *, limit: int = 100) -> list[QualityRun]:
        return [
            QualityRun.model_validate(raw)
            for raw in self._list_documents("quality_runs", tenant, limit=limit)
        ]

    # ---- 剖析 ----

    def save_profile(self, profile: QualityProfile) -> QualityProfile:
        self._insert_document(
            "quality_profiles", "profile_id", profile.profile_id, profile.tenant,
            profile.model_dump(mode="json"), created_at=profile.captured_at.isoformat(),
        )
        return profile

    def get_profile(self, tenant: str, profile_id: str) -> QualityProfile | None:
        raw = self._get_document("quality_profiles", "profile_id", profile_id, tenant)
        return QualityProfile.model_validate(raw) if raw else None

    def list_profiles(self, tenant: str, *, limit: int = 100) -> list[QualityProfile]:
        return [
            QualityProfile.model_validate(raw)
            for raw in self._list_documents("quality_profiles", tenant, limit=limit)
        ]

    # ---- 漂移 ----

    def save_drift(self, result: DriftResult) -> DriftResult:
        self._insert_document(
            "quality_drift", "drift_id", result.drift_id, result.tenant,
            result.model_dump(mode="json"), created_at=result.created_at.isoformat(),
        )
        return result

    def list_drift(self, tenant: str, *, limit: int = 200) -> list[DriftResult]:
        return [
            DriftResult.model_validate(raw)
            for raw in self._list_documents("quality_drift", tenant, limit=limit)
        ]

    # ---- 告警 ----

    def save_alert(self, alert: QualityAlert) -> QualityAlert:
        self._insert_document(
            "quality_alerts", "alert_id", alert.alert_id, alert.tenant,
            alert.model_dump(mode="json"), created_at=alert.created_at.isoformat(),
        )
        return alert

    def get_alert(self, tenant: str, alert_id: str) -> QualityAlert | None:
        raw = self._get_document("quality_alerts", "alert_id", alert_id, tenant)
        return QualityAlert.model_validate(raw) if raw else None

    def list_alerts(
        self, tenant: str, *, status: str | None = None, limit: int = 200
    ) -> list[QualityAlert]:
        alerts = [
            QualityAlert.model_validate(raw)
            for raw in self._list_documents("quality_alerts", tenant, limit=limit)
        ]
        if status:
            alerts = [alert for alert in alerts if alert.status.value == status]
        return alerts

    # ---- 阻断 ----

    def save_block(self, block: QualityBlock) -> QualityBlock:
        self._insert_document(
            "quality_blocks", "block_id", block.block_id, block.tenant,
            block.model_dump(mode="json"), created_at=block.created_at.isoformat(),
        )
        return block

    def list_blocks(self, tenant: str, *, active_only: bool = False, limit: int = 500) -> list[QualityBlock]:
        where = "AND active = 1" if active_only else ""
        return [
            QualityBlock.model_validate(raw)
            for raw in self._list_documents("quality_blocks", tenant, limit=limit, where=where)
        ]

    def active_blocks(self, tenant: str) -> list[QualityBlock]:
        return self.list_blocks(tenant, active_only=True)

    def release_blocks(
        self,
        tenant: str,
        *,
        rule_id: str | None = None,
        target_key: str | None = None,
        alert_id: str | None = None,
        block_id: str | None = None,
        released_by: str = "system",
        reason: str = "",
    ) -> list[QualityBlock]:
        """释放匹配的生效阻断；返回被释放的阻断列表。"""
        released: list[QualityBlock] = []
        for block in self.active_blocks(tenant):
            if block_id and block.block_id != block_id:
                continue
            if alert_id and block.alert_id != alert_id:
                continue
            if rule_id and block.rule_id != rule_id:
                continue
            if target_key and _target_key(block.target) != target_key:
                continue
            if not any((block_id, alert_id, rule_id, target_key)):
                # 未指定任何匹配条件时不允许清空全部阻断
                continue
            updated = block.model_copy(
                update={
                    "active": False,
                    "released_at": datetime.now(timezone.utc),
                    "released_by": released_by,
                }
            )
            if reason:
                updated = updated.model_copy(
                    update={"reason": f"{block.reason}（已释放: {reason}）"}
                )
            self.save_block(updated)
            released.append(updated)
        return released

    # ---- 质量 fact ----

    def save_fact(self, record: QualityFact) -> QualityFact:
        self._insert_document(
            "quality_facts", "fact_id", record.fact.fact_id, record.tenant,
            record.model_dump(mode="json"), created_at=record.created_at.isoformat(),
        )
        return record

    def get_fact(self, tenant: str, fact_id: str) -> QualityFact | None:
        raw = self._get_document("quality_facts", "fact_id", fact_id, tenant)
        return QualityFact.model_validate(raw) if raw else None

    def list_facts(self, tenant: str, *, limit: int = 200) -> list[QualityFact]:
        return [
            QualityFact.model_validate(raw)
            for raw in self._list_documents("quality_facts", tenant, limit=limit)
        ]

    # ---- 治理 Agent ----

    def save_suggestion(self, suggestion: AgentSuggestion) -> AgentSuggestion:
        self._insert_document(
            "quality_suggestions", "suggestion_id", suggestion.suggestion_id,
            suggestion.tenant, suggestion.model_dump(mode="json"),
            created_at=suggestion.created_at.isoformat(),
        )
        return suggestion

    def get_suggestion(self, tenant: str, suggestion_id: str) -> AgentSuggestion | None:
        raw = self._get_document(
            "quality_suggestions", "suggestion_id", suggestion_id, tenant
        )
        return AgentSuggestion.model_validate(raw) if raw else None

    def list_suggestions(
        self, tenant: str, *, status: str | None = None, kind: str | None = None
    ) -> list[AgentSuggestion]:
        suggestions = [
            AgentSuggestion.model_validate(raw)
            for raw in self._list_documents("quality_suggestions", tenant, limit=500)
        ]
        if status:
            suggestions = [item for item in suggestions if item.status.value == status]
        if kind:
            suggestions = [item for item in suggestions if item.kind.value == kind]
        return suggestions

    def save_agent_run(self, run: AgentRun) -> AgentRun:
        self._insert_document(
            "agent_runs", "run_id", run.run_id, run.tenant,
            run.model_dump(mode="json"), created_at=run.created_at.isoformat(),
        )
        return run

    def list_agent_runs(self, tenant: str, *, limit: int = 100) -> list[AgentRun]:
        return [
            AgentRun.model_validate(raw)
            for raw in self._list_documents("agent_runs", tenant, limit=limit)
        ]


def _target_key(target: Any) -> str:
    return f"{target.tenant or ''}|{target.source_id or ''}|{target.entity_type or ''}|{target.asset_ref or ''}"
