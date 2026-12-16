"""管线运行时持久化：SQLite 存放运行、DAG 运行、分层物化表、调度状态与 Bundle。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.infra.paths import default_data_dir
from core.pipeline.models import (
    BundleDocument,
    DagRun,
    PipelineRun,
    ScheduleState,
    TableInfo,
)


class PipelineRuntimeStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = (
            Path(path) if path is not None else default_data_dir() / "pipelines.db"
        )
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
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    run_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    pipeline_id TEXT NOT NULL,
                    idempotency_key TEXT,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pipeline_runs_tenant
                    ON pipeline_runs (tenant, created_at);
                CREATE INDEX IF NOT EXISTS idx_pipeline_runs_idem
                    ON pipeline_runs (tenant, pipeline_id, idempotency_key);

                CREATE TABLE IF NOT EXISTS dag_runs (
                    dag_run_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_dag_runs_tenant
                    ON dag_runs (tenant, created_at);

                CREATE TABLE IF NOT EXISTS pipeline_table_meta (
                    tenant TEXT NOT NULL,
                    pipeline_id TEXT NOT NULL,
                    layer_id TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    pipeline_version INTEGER NOT NULL,
                    run_id TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tenant, pipeline_id, layer_id)
                );

                CREATE TABLE IF NOT EXISTS pipeline_table_rows (
                    tenant TEXT NOT NULL,
                    pipeline_id TEXT NOT NULL,
                    layer_id TEXT NOT NULL,
                    row_index INTEGER NOT NULL,
                    document TEXT NOT NULL,
                    PRIMARY KEY (tenant, pipeline_id, layer_id, row_index)
                );

                CREATE TABLE IF NOT EXISTS pipeline_bundles (
                    bundle_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pipeline_bundles_tenant
                    ON pipeline_bundles (tenant, created_at);

                CREATE TABLE IF NOT EXISTS pipeline_schedule_state (
                    tenant TEXT NOT NULL,
                    pipeline_id TEXT NOT NULL,
                    last_slot TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tenant, pipeline_id)
                );
                """
            )
        self._initialized = True

    # ---- 管线运行 ----

    def save_run(self, run: PipelineRun) -> PipelineRun:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO pipeline_runs
                    (run_id, tenant, pipeline_id, idempotency_key, created_at, document)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.tenant,
                    run.pipeline_id,
                    run.idempotency_key,
                    run.started_at.isoformat(),
                    run.model_dump_json(),
                ),
            )
        return run

    def get_run(self, tenant: str, run_id: str) -> PipelineRun | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM pipeline_runs WHERE run_id = ? AND tenant = ?",
                (run_id, tenant),
            ).fetchone()
        return PipelineRun.model_validate_json(row["document"]) if row else None

    def find_idempotent_run(
        self, tenant: str, pipeline_id: str, idempotency_key: str
    ) -> PipelineRun | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT document FROM pipeline_runs
                WHERE tenant = ? AND pipeline_id = ? AND idempotency_key = ?
                ORDER BY created_at DESC, rowid DESC LIMIT 1
                """,
                (tenant, pipeline_id, idempotency_key),
            ).fetchone()
        return PipelineRun.model_validate_json(row["document"]) if row else None

    def list_runs(
        self, tenant: str, *, pipeline_id: str | None = None, limit: int = 100
    ) -> list[PipelineRun]:
        self._ensure_initialized()
        query = "SELECT document FROM pipeline_runs WHERE tenant = ?"
        params: list[Any] = [tenant]
        if pipeline_id:
            query += " AND pipeline_id = ?"
            params.append(pipeline_id)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [PipelineRun.model_validate_json(row["document"]) for row in rows]

    # ---- DAG 运行 ----

    def save_dag_run(self, run: DagRun) -> DagRun:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO dag_runs (dag_run_id, tenant, created_at, document)
                VALUES (?, ?, ?, ?)
                """,
                (
                    run.dag_run_id,
                    run.tenant,
                    run.started_at.isoformat(),
                    run.model_dump_json(),
                ),
            )
        return run

    def get_dag_run(self, tenant: str, dag_run_id: str) -> DagRun | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM dag_runs WHERE dag_run_id = ? AND tenant = ?",
                (dag_run_id, tenant),
            ).fetchone()
        return DagRun.model_validate_json(row["document"]) if row else None

    def list_dag_runs(self, tenant: str, *, limit: int = 100) -> list[DagRun]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT document FROM dag_runs WHERE tenant = ?
                ORDER BY created_at DESC, rowid DESC LIMIT ?
                """,
                (tenant, limit),
            ).fetchall()
        return [DagRun.model_validate_json(row["document"]) for row in rows]

    # ---- 分层物化表 ----

    def replace_pipeline_tables(
        self,
        *,
        tenant: str,
        pipeline_id: str,
        pipeline_version: int,
        run_id: str,
        tables: list[dict[str, Any]],
        updated_at: datetime,
    ) -> None:
        """在一个事务中替换该管线全部分层表：失败回滚，重复执行结果一致（幂等）。"""
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM pipeline_table_rows WHERE tenant = ? AND pipeline_id = ?",
                (tenant, pipeline_id),
            )
            connection.execute(
                "DELETE FROM pipeline_table_meta WHERE tenant = ? AND pipeline_id = ?",
                (tenant, pipeline_id),
            )
            for table in tables:
                layer_id = str(table["layer_id"])
                rows: list[dict[str, Any]] = table["rows"]
                connection.execute(
                    """
                    INSERT INTO pipeline_table_meta
                        (tenant, pipeline_id, layer_id, layer, pipeline_version, run_id, row_count, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant,
                        pipeline_id,
                        layer_id,
                        str(table["layer"]),
                        pipeline_version,
                        run_id,
                        len(rows),
                        updated_at.isoformat(),
                    ),
                )
                connection.executemany(
                    """
                    INSERT INTO pipeline_table_rows
                        (tenant, pipeline_id, layer_id, row_index, document)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            tenant,
                            pipeline_id,
                            layer_id,
                            index,
                            json.dumps(row, ensure_ascii=False, default=str),
                        )
                        for index, row in enumerate(rows)
                    ],
                )

    def list_tables(self, tenant: str) -> list[TableInfo]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM pipeline_table_meta WHERE tenant = ?
                ORDER BY pipeline_id, layer_id
                """,
                (tenant,),
            ).fetchall()
        return [self._table_info(row) for row in rows]

    def get_table_info(
        self, tenant: str, pipeline_id: str, layer_id: str
    ) -> TableInfo | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM pipeline_table_meta
                WHERE tenant = ? AND pipeline_id = ? AND layer_id = ?
                """,
                (tenant, pipeline_id, layer_id),
            ).fetchone()
        return self._table_info(row) if row else None

    def get_table_rows(
        self, tenant: str, pipeline_id: str, layer_id: str, *, limit: int = 1000
    ) -> list[dict[str, Any]]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT document FROM pipeline_table_rows
                WHERE tenant = ? AND pipeline_id = ? AND layer_id = ?
                ORDER BY row_index LIMIT ?
                """,
                (tenant, pipeline_id, layer_id, limit),
            ).fetchall()
        return [json.loads(row["document"]) for row in rows]

    @staticmethod
    def _table_info(row: sqlite3.Row) -> TableInfo:
        return TableInfo(
            tenant=row["tenant"],
            pipeline_id=row["pipeline_id"],
            layer_id=row["layer_id"],
            layer=row["layer"],
            pipeline_version=row["pipeline_version"],
            run_id=row["run_id"],
            row_count=row["row_count"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    # ---- Bundle ----

    def save_bundle(self, bundle: BundleDocument) -> BundleDocument:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO pipeline_bundles
                    (bundle_id, tenant, created_at, document)
                VALUES (?, ?, ?, ?)
                """,
                (
                    bundle.bundle_id,
                    bundle.tenant,
                    bundle.created_at.isoformat(),
                    bundle.model_dump_json(),
                ),
            )
        return bundle

    def get_bundle(self, tenant: str, bundle_id: str) -> BundleDocument | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM pipeline_bundles WHERE bundle_id = ? AND tenant = ?",
                (bundle_id, tenant),
            ).fetchone()
        return BundleDocument.model_validate_json(row["document"]) if row else None

    def list_bundles(self, tenant: str, *, limit: int = 100) -> list[BundleDocument]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT document FROM pipeline_bundles WHERE tenant = ?
                ORDER BY created_at DESC, rowid DESC LIMIT ?
                """,
                (tenant, limit),
            ).fetchall()
        return [BundleDocument.model_validate_json(row["document"]) for row in rows]

    # ---- 调度状态 ----

    def get_schedule_state(self, tenant: str, pipeline_id: str) -> ScheduleState | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM pipeline_schedule_state
                WHERE tenant = ? AND pipeline_id = ?
                """,
                (tenant, pipeline_id),
            ).fetchone()
        if row is None:
            return None
        return ScheduleState(
            tenant=row["tenant"],
            pipeline_id=row["pipeline_id"],
            last_slot=(
                datetime.fromisoformat(row["last_slot"]) if row["last_slot"] else None
            ),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def list_schedule_states(self, tenant: str) -> list[ScheduleState]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM pipeline_schedule_state WHERE tenant = ? ORDER BY pipeline_id",
                (tenant,),
            ).fetchall()
        return [
            ScheduleState(
                tenant=row["tenant"],
                pipeline_id=row["pipeline_id"],
                last_slot=(
                    datetime.fromisoformat(row["last_slot"]) if row["last_slot"] else None
                ),
                updated_at=datetime.fromisoformat(row["updated_at"]),
            )
            for row in rows
        ]

    def save_schedule_state(self, state: ScheduleState) -> ScheduleState:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO pipeline_schedule_state
                    (tenant, pipeline_id, last_slot, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    state.tenant,
                    state.pipeline_id,
                    state.last_slot.isoformat() if state.last_slot else None,
                    state.updated_at.isoformat(),
                ),
            )
        return state
