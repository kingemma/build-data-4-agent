"""BI 问数与仪表盘持久化（SQLite，租户隔离）。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from core.bi.models import BiDashboard, BiQueryRecord
from core.infra.paths import default_data_dir


class BiStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else default_data_dir() / "bi.db"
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
                CREATE TABLE IF NOT EXISTS bi_queries (
                    query_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bi_queries_tenant
                    ON bi_queries (tenant, created_at);

                CREATE TABLE IF NOT EXISTS bi_dashboards (
                    dashboard_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bi_dashboards_tenant
                    ON bi_dashboards (tenant, updated_at);
                """
            )
        self._initialized = True

    def save_query(self, record: BiQueryRecord) -> BiQueryRecord:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO bi_queries (query_id, tenant, created_at, document)
                VALUES (?, ?, ?, ?)
                """,
                (
                    record.query_id,
                    record.tenant,
                    record.created_at.isoformat(),
                    record.model_dump_json(),
                ),
            )
        return record

    def get_query(self, tenant: str, query_id: str) -> BiQueryRecord | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM bi_queries WHERE query_id = ? AND tenant = ?",
                (query_id, tenant),
            ).fetchone()
        if row is None:
            return None
        return BiQueryRecord.model_validate_json(row["document"])

    def list_queries(self, tenant: str, *, limit: int = 50) -> list[BiQueryRecord]:
        self._ensure_initialized()
        limit = max(1, min(limit, 200))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT document FROM bi_queries
                WHERE tenant = ?
                ORDER BY created_at DESC, query_id DESC
                LIMIT ?
                """,
                (tenant, limit),
            ).fetchall()
        return [BiQueryRecord.model_validate_json(row["document"]) for row in rows]

    def count_queries(self, tenant: str) -> int:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM bi_queries WHERE tenant = ?",
                (tenant,),
            ).fetchone()
        return int(row["total"]) if row else 0

    def save_dashboard(self, dashboard: BiDashboard) -> BiDashboard:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO bi_dashboards (dashboard_id, tenant, updated_at, document)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(dashboard_id) DO UPDATE SET
                    tenant = excluded.tenant,
                    updated_at = excluded.updated_at,
                    document = excluded.document
                """,
                (
                    dashboard.dashboard_id,
                    dashboard.tenant,
                    dashboard.updated_at.isoformat(),
                    dashboard.model_dump_json(),
                ),
            )
        return dashboard

    def get_dashboard(self, tenant: str, dashboard_id: str) -> BiDashboard | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT document FROM bi_dashboards
                WHERE dashboard_id = ? AND tenant = ?
                """,
                (dashboard_id, tenant),
            ).fetchone()
        if row is None:
            return None
        return BiDashboard.model_validate_json(row["document"])

    def list_dashboards(self, tenant: str) -> list[BiDashboard]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT document FROM bi_dashboards
                WHERE tenant = ?
                ORDER BY updated_at DESC, dashboard_id DESC
                """,
                (tenant,),
            ).fetchall()
        return [BiDashboard.model_validate_json(row["document"]) for row in rows]

    def delete_dashboard(self, tenant: str, dashboard_id: str) -> bool:
        self._ensure_initialized()
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM bi_dashboards WHERE dashboard_id = ? AND tenant = ?",
                (dashboard_id, tenant),
            )
            return cursor.rowcount > 0
