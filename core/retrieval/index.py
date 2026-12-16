"""持久化向量索引（SQLite）：按 tenant + ACL scope + event_time 前置过滤候选。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from core.retrieval.models import RetrievalDocument


class VectorIndexStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS retrieval_vectors (
                    tenant TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    event_ts REAL NOT NULL,
                    scopes TEXT NOT NULL,
                    document TEXT NOT NULL,
                    vector TEXT NOT NULL,
                    model TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (tenant, doc_id)
                )
                """
            )

    @staticmethod
    def _document_to_json(document: RetrievalDocument) -> str:
        return document.model_dump_json()

    def upsert(
        self,
        tenant: str,
        documents: list[RetrievalDocument],
        vectors: list[list[float]],
        *,
        model: str,
    ) -> int:
        if not tenant:
            raise ValueError("tenant 不可为空")
        if len(documents) != len(vectors):
            raise ValueError("文档数量与向量数量不一致")
        if not documents:
            return 0
        now = datetime.now().astimezone().isoformat()
        with sqlite3.connect(self._path) as connection:
            for document, vector in zip(documents, vectors):
                if document.tenant != tenant:
                    raise ValueError("文档 tenant 与索引 tenant 不一致")
                event_ts = document.event_time.timestamp() if document.event_time else 0.0
                connection.execute(
                    """
                    INSERT OR REPLACE INTO retrieval_vectors
                    (tenant, doc_id, event_ts, scopes, document, vector, model, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant,
                        document.doc_id,
                        event_ts,
                        json.dumps(document.scopes, ensure_ascii=False),
                        self._document_to_json(document),
                        json.dumps(vector),
                        model,
                        now,
                    ),
                )
        return len(documents)

    def fetch_candidates(
        self,
        *,
        tenant: str,
        allowed_scopes: set[str] | frozenset[str],
        as_of: datetime | None = None,
        limit: int = 10000,
    ) -> list[RetrievalDocument]:
        """前置过滤：SQL 过滤 tenant / as_of，ACL 要求文档 scopes 全部被身份覆盖。"""
        if not tenant:
            raise ValueError("tenant 不可为空")
        query = "SELECT scopes, document FROM retrieval_vectors WHERE tenant = ?"
        params: list[Any] = [tenant]
        if as_of is not None:
            query += " AND event_ts <= ?"
            params.append(as_of.timestamp())
        query += " ORDER BY event_ts DESC, doc_id ASC"
        with sqlite3.connect(self._path) as connection:
            rows = connection.execute(query, params).fetchall()
        documents: list[RetrievalDocument] = []
        for raw_scopes, raw_document in rows:
            try:
                scopes = set(json.loads(raw_scopes))
            except (TypeError, ValueError):
                continue
            if not scopes.issubset(set(allowed_scopes)):
                continue
            documents.append(RetrievalDocument.model_validate_json(raw_document))
            if len(documents) >= limit:
                break
        return documents

    def get_vectors(
        self, tenant: str, doc_ids: list[str], *, model: str
    ) -> dict[str, list[float]]:
        if not tenant or not doc_ids:
            return {}
        placeholders = ",".join("?" for _ in doc_ids)
        with sqlite3.connect(self._path) as connection:
            rows = connection.execute(
                f"SELECT doc_id, vector FROM retrieval_vectors "
                f"WHERE tenant = ? AND model = ? AND doc_id IN ({placeholders})",
                (tenant, model, *doc_ids),
            ).fetchall()
        return {doc_id: [float(value) for value in json.loads(vector)] for doc_id, vector in rows}

    def delete(self, tenant: str, doc_ids: list[str]) -> int:
        if not tenant or not doc_ids:
            return 0
        placeholders = ",".join("?" for _ in doc_ids)
        with sqlite3.connect(self._path) as connection:
            cursor = connection.execute(
                f"DELETE FROM retrieval_vectors WHERE tenant = ? AND doc_id IN ({placeholders})",
                (tenant, *doc_ids),
            )
            return cursor.rowcount

    def clear(self, tenant: str) -> int:
        with sqlite3.connect(self._path) as connection:
            cursor = connection.execute(
                "DELETE FROM retrieval_vectors WHERE tenant = ?", (tenant,)
            )
            return cursor.rowcount

    def stats(self, tenant: str | None = None) -> dict[str, Any]:
        with sqlite3.connect(self._path) as connection:
            if tenant is None:
                total = connection.execute(
                    "SELECT COUNT(*) FROM retrieval_vectors"
                ).fetchone()[0]
                tenants = [
                    row[0]
                    for row in connection.execute(
                        "SELECT DISTINCT tenant FROM retrieval_vectors ORDER BY tenant"
                    ).fetchall()
                ]
                models = [
                    row[0]
                    for row in connection.execute(
                        "SELECT DISTINCT model FROM retrieval_vectors ORDER BY model"
                    ).fetchall()
                ]
            else:
                total = connection.execute(
                    "SELECT COUNT(*) FROM retrieval_vectors WHERE tenant = ?", (tenant,)
                ).fetchone()[0]
                tenants = [tenant] if total else []
                models = [
                    row[0]
                    for row in connection.execute(
                        "SELECT DISTINCT model FROM retrieval_vectors WHERE tenant = ?",
                        (tenant,),
                    ).fetchall()
                ]
        return {
            "path": str(self._path),
            "documents": total,
            "tenants": tenants,
            "models": models,
        }
