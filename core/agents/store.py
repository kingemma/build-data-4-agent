"""多 Agent 运行时持久化：审批、运行记录与四层记忆（SQLite，租户隔离）。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from core.agents.models import (
    AgentPipelineRun,
    AgentRun,
    ApprovalRequest,
    ApprovalStatus,
    MemoryEntry,
)
from core.infra.paths import default_data_dir


class AgentRuntimeStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = (
            Path(path) if path is not None else default_data_dir() / "agents.db"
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
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_approvals_tenant
                    ON approvals (tenant, status, created_at);

                CREATE TABLE IF NOT EXISTS agent_runs (
                    run_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_agent_runs_tenant
                    ON agent_runs (tenant, created_at);

                CREATE TABLE IF NOT EXISTS agent_pipeline_runs (
                    pipeline_run_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    pipeline_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_agent_pipeline_runs_tenant
                    ON agent_pipeline_runs (tenant, created_at);

                CREATE TABLE IF NOT EXISTS memory_entries (
                    memory_id TEXT PRIMARY KEY,
                    tenant TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    key TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    document TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memory_entries_scope
                    ON memory_entries (tenant, workspace, layer, created_at);
                CREATE INDEX IF NOT EXISTS idx_memory_entries_key
                    ON memory_entries (tenant, workspace, layer, key);
                """
            )
        self._initialized = True

    # ---- 审批 ----

    def save_approval(self, request: ApprovalRequest) -> ApprovalRequest:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO approvals "
                "(approval_id, tenant, status, created_at, document) VALUES (?, ?, ?, ?, ?)",
                (
                    request.approval_id,
                    request.tenant,
                    request.status.value,
                    request.requested_at.isoformat(),
                    json.dumps(request.model_dump(mode="json"), ensure_ascii=False),
                ),
            )
        return request

    def get_approval(self, tenant: str, approval_id: str) -> ApprovalRequest | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM approvals WHERE approval_id = ? AND tenant = ?",
                (approval_id, tenant),
            ).fetchone()
        return ApprovalRequest.model_validate(json.loads(row["document"])) if row else None

    def list_approvals(
        self, tenant: str, *, status: str | None = None, limit: int = 200
    ) -> list[ApprovalRequest]:
        self._ensure_initialized()
        query = "SELECT document FROM approvals WHERE tenant = ?"
        params: list[Any] = [tenant]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, tuple(params)).fetchall()
        return [
            ApprovalRequest.model_validate(json.loads(row["document"]))
            for row in rows
        ]

    def decide_approval(
        self, approval_id: str, *, tenant: str, document: dict[str, Any]
    ) -> bool:
        """原子决策：仅当当前状态为 pending 时更新，保证并发下只有一次生效。"""
        self._ensure_initialized()
        status = str(document.get("status") or "")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE approvals SET status = ?, document = ? "
                "WHERE approval_id = ? AND tenant = ? AND status = ?",
                (
                    status,
                    json.dumps(document, ensure_ascii=False),
                    approval_id,
                    tenant,
                    ApprovalStatus.PENDING.value,
                ),
            )
            return cursor.rowcount == 1

    def update_approval(
        self, approval_id: str, *, tenant: str, document: dict[str, Any]
    ) -> bool:
        self._ensure_initialized()
        status = str(document.get("status") or "")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE approvals SET status = ?, document = ? "
                "WHERE approval_id = ? AND tenant = ?",
                (
                    status,
                    json.dumps(document, ensure_ascii=False),
                    approval_id,
                    tenant,
                ),
            )
            return cursor.rowcount == 1

    # ---- Agent 运行 ----

    def save_run(self, run: AgentRun) -> AgentRun:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO agent_runs "
                "(run_id, tenant, agent_id, created_at, document) VALUES (?, ?, ?, ?, ?)",
                (
                    run.run_id,
                    run.tenant,
                    run.agent_id,
                    run.started_at.isoformat(),
                    json.dumps(run.model_dump(mode="json"), ensure_ascii=False),
                ),
            )
        return run

    def get_run(self, tenant: str, run_id: str) -> AgentRun | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM agent_runs WHERE run_id = ? AND tenant = ?",
                (run_id, tenant),
            ).fetchone()
        return AgentRun.model_validate(json.loads(row["document"])) if row else None

    def list_runs(
        self, tenant: str, *, agent_id: str | None = None, limit: int = 100
    ) -> list[AgentRun]:
        self._ensure_initialized()
        query = "SELECT document FROM agent_runs WHERE tenant = ?"
        params: list[Any] = [tenant]
        if agent_id:
            query += " AND agent_id = ?"
            params.append(agent_id)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, tuple(params)).fetchall()
        return [AgentRun.model_validate(json.loads(row["document"])) for row in rows]

    # ---- Agent 流水线运行 ----

    def save_pipeline_run(self, run: AgentPipelineRun) -> AgentPipelineRun:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO agent_pipeline_runs "
                "(pipeline_run_id, tenant, pipeline_id, created_at, document) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    run.pipeline_run_id,
                    run.tenant,
                    run.pipeline_id,
                    run.started_at.isoformat(),
                    json.dumps(run.model_dump(mode="json"), ensure_ascii=False),
                ),
            )
        return run

    def get_pipeline_run(
        self, tenant: str, pipeline_run_id: str
    ) -> AgentPipelineRun | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM agent_pipeline_runs "
                "WHERE pipeline_run_id = ? AND tenant = ?",
                (pipeline_run_id, tenant),
            ).fetchone()
        return (
            AgentPipelineRun.model_validate(json.loads(row["document"]))
            if row
            else None
        )

    def list_pipeline_runs(
        self, tenant: str, *, pipeline_id: str | None = None, limit: int = 100
    ) -> list[AgentPipelineRun]:
        self._ensure_initialized()
        query = "SELECT document FROM agent_pipeline_runs WHERE tenant = ?"
        params: list[Any] = [tenant]
        if pipeline_id:
            query += " AND pipeline_id = ?"
            params.append(pipeline_id)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, tuple(params)).fetchall()
        return [
            AgentPipelineRun.model_validate(json.loads(row["document"]))
            for row in rows
        ]

    # ---- 四层记忆 ----

    def save_memory(self, entry: MemoryEntry) -> MemoryEntry:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO memory_entries "
                "(memory_id, tenant, workspace, layer, key, session_id, created_at, document) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entry.memory_id,
                    entry.tenant,
                    entry.workspace,
                    entry.layer.value,
                    entry.key,
                    entry.session_id,
                    entry.created_at.isoformat(),
                    json.dumps(entry.model_dump(mode="json"), ensure_ascii=False),
                ),
            )
        return entry

    def get_memory(self, tenant: str, memory_id: str) -> MemoryEntry | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT document FROM memory_entries "
                "WHERE memory_id = ? AND tenant = ?",
                (memory_id, tenant),
            ).fetchone()
        return MemoryEntry.model_validate(json.loads(row["document"])) if row else None

    def delete_memory(self, tenant: str, memory_id: str) -> bool:
        self._ensure_initialized()
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM memory_entries WHERE memory_id = ? AND tenant = ?",
                (memory_id, tenant),
            )
            return cursor.rowcount > 0

    def list_memory(
        self,
        tenant: str,
        *,
        workspace: str | None = None,
        layer: str | None = None,
        session_id: str | None = None,
        key: str | None = None,
        limit: int = 2000,
    ) -> list[MemoryEntry]:
        self._ensure_initialized()
        query = "SELECT document FROM memory_entries WHERE tenant = ?"
        params: list[Any] = [tenant]
        if workspace is not None:
            query += " AND workspace = ?"
            params.append(workspace)
        if layer is not None:
            query += " AND layer = ?"
            params.append(layer)
        if session_id is not None:
            query += " AND session_id = ?"
            params.append(session_id)
        if key is not None:
            query += " AND key = ?"
            params.append(key)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, tuple(params)).fetchall()
        return [
            MemoryEntry.model_validate(json.loads(row["document"]))
            for row in rows
        ]

    def find_latest_memory_key(
        self, tenant: str, workspace: str, layer: str, key: str
    ) -> MemoryEntry | None:
        entries = self.list_memory(
            tenant, workspace=workspace, layer=layer, key=key, limit=200
        )
        if not entries:
            return None
        return max(entries, key=lambda item: (item.version, item.created_at))

    def delete_memory_ids(self, tenant: str, memory_ids: list[str]) -> int:
        if not memory_ids:
            return 0
        self._ensure_initialized()
        with self._connect() as connection:
            placeholders = ",".join("?" for _ in memory_ids)
            cursor = connection.execute(
                f"DELETE FROM memory_entries WHERE tenant = ? AND memory_id IN ({placeholders})",
                (tenant, *memory_ids),
            )
            return int(cursor.rowcount)
