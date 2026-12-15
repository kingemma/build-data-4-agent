"""已解析 Fact 的字段血缘持久化：SQLite 落盘，重启后 explain_provenance 仍可追溯。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from core.models import Fact, UnifiedEvent
from core.semantic_layer.models import FieldMapping, MetricDefinition


class ResolvedFactStore:
    """以 fact_id 为键保存已解析 Fact 及其事件、映射与指标定义。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS resolved_facts (
                    fact_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                )
                """
            )

    def save(self, fact_id: str, document: dict[str, Any]) -> None:
        import json

        serialized = json.dumps(document, ensure_ascii=False)
        with sqlite3.connect(self._path) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO resolved_facts (fact_id, payload) VALUES (?, ?)",
                (fact_id, serialized),
            )

    def load_document(self, fact_id: str) -> dict[str, Any] | None:
        import json

        with sqlite3.connect(self._path) as connection:
            row = connection.execute(
                "SELECT payload FROM resolved_facts WHERE fact_id = ?", (fact_id,)
            ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])


def serialize_resolved(item: Any) -> dict[str, Any]:
    return {
        "fact": item.fact.model_dump(mode="json"),
        "events": [event.model_dump(mode="json") for event in item.events],
        "mappings": [mapping.model_dump(mode="json") for mapping in item.mappings],
        "metric": item.metric.model_dump(mode="json"),
    }


def deserialize_resolved(document: dict[str, Any]) -> Any:
    from core.semantic_layer.resolver import ResolvedFact

    return ResolvedFact(
        fact=Fact.model_validate(document["fact"]),
        events=[UnifiedEvent.model_validate(item) for item in document["events"]],
        mappings=[FieldMapping.model_validate(item) for item in document["mappings"]],
        metric=MetricDefinition.model_validate(document["metric"]),
    )
