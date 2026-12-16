"""安全域运行时持久化：三要素熔断事件与人工重置记录（SQLite，租户隔离）。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.infra.paths import default_data_dir


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class SecurityRuntimeStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = (
            Path(path) if path is not None else default_data_dir() / "security.db"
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
                CREATE TABLE IF NOT EXISTS circuit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    factor TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_circuit_events_scope
                    ON circuit_events (tenant, scope, created_at);

                CREATE TABLE IF NOT EXISTS circuit_resets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_circuit_resets_scope
                    ON circuit_resets (tenant, scope, created_at);
                """
            )
        self._initialized = True

    def add_circuit_event(
        self,
        *,
        tenant: str,
        scope: str,
        factor: str,
        detail: dict[str, Any],
        created_at: datetime,
    ) -> None:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO circuit_events (tenant, scope, factor, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    tenant,
                    scope,
                    factor,
                    json.dumps(detail, ensure_ascii=False),
                    created_at.astimezone(timezone.utc).isoformat(),
                ),
            )

    def list_circuit_events(
        self, *, tenant: str, scope: str, since: datetime | None = None
    ) -> list[dict[str, Any]]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT factor, detail, created_at FROM circuit_events "
                "WHERE tenant = ? AND scope = ? ORDER BY id ASC",
                (tenant, scope),
            ).fetchall()
        events: list[dict[str, Any]] = []
        for row in rows:
            moment = _parse_time(row["created_at"])
            if since is not None and moment < since:
                continue
            events.append(
                {
                    "factor": row["factor"],
                    "detail": json.loads(row["detail"]),
                    "created_at": row["created_at"],
                }
            )
        return events

    def last_circuit_reset(self, *, tenant: str, scope: str) -> datetime | None:
        self._ensure_initialized()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT created_at FROM circuit_resets "
                "WHERE tenant = ? AND scope = ? ORDER BY id DESC LIMIT 1",
                (tenant, scope),
            ).fetchone()
        return _parse_time(row["created_at"]) if row else None

    def add_circuit_reset(
        self, *, tenant: str, scope: str, actor: str, created_at: datetime
    ) -> None:
        self._ensure_initialized()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO circuit_resets (tenant, scope, actor, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    tenant,
                    scope,
                    actor,
                    created_at.astimezone(timezone.utc).isoformat(),
                ),
            )

    def list_circuit_scopes(self, tenant: str) -> list[str]:
        self._ensure_initialized()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT scope FROM circuit_events WHERE tenant = ? "
                "UNION SELECT DISTINCT scope FROM circuit_resets WHERE tenant = ? "
                "ORDER BY scope",
                (tenant, tenant),
            ).fetchall()
        return [str(row["scope"]) for row in rows]
