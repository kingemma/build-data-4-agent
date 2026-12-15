"""加载并查询声明式语义定义。口径变更通过升版本 / 新增映射行实现。"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from core.errors import ContractViolationError
from core.semantic_layer.models import EntityDefinition, FieldMapping, MetricDefinition

SEMANTICS_DIR = Path(__file__).resolve().parent.parent.parent / "semantics"
SYSTEM_METRIC_URN = "urn:metric:event_observed:v1"


class SemanticRepository:
    def __init__(self, definitions_dir: Path = SEMANTICS_DIR) -> None:
        self._dir = definitions_dir
        self._entities = {
            item["entity_type"]: EntityDefinition(**item)
            for item in self._load("entities.yaml")["entities"]
        }
        metrics = [MetricDefinition(**item) for item in self._load("metrics.yaml")["metrics"]]
        self._metrics = {metric.metric_urn: metric for metric in metrics}
        self._mappings = [
            FieldMapping(**item) for item in self._load("mappings.yaml")["mappings"]
        ]
        if len(self.core_metrics) < 5:
            raise ContractViolationError("M1 至少需要 5 个声明式核心指标")
        if not self._entities:
            raise ContractViolationError("语义实体定义为空")

    def _load(self, filename: str) -> dict:
        path = self._dir / filename
        if not path.exists():
            raise ContractViolationError(f"语义定义不存在: {path}")
        with path.open(encoding="utf-8") as handle:
            return yaml.safe_load(handle)

    @property
    def core_metrics(self) -> list[MetricDefinition]:
        return [metric for metric in self._metrics.values() if metric.kind == "core"]

    @property
    def system_metric(self) -> MetricDefinition:
        return self._metrics[SYSTEM_METRIC_URN]

    @property
    def mappings(self) -> list[FieldMapping]:
        return list(self._mappings)

    def entity(self, entity_type: str) -> EntityDefinition:
        return self._entities[entity_type]

    def metric(self, metric_urn: str) -> MetricDefinition | None:
        return self._metrics.get(metric_urn)

    def resolve_metric(self, query: str) -> MetricDefinition | None:
        lowered = query.lower()
        for metric in self.core_metrics:
            if any(alias.lower() in lowered for alias in metric.aliases):
                return metric
        return None

    def mappings_for(
        self, metric_urn: str, source_schema: str, at: datetime
    ) -> list[FieldMapping]:
        moment = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        return [
            mapping
            for mapping in self._mappings
            if mapping.metric_urn == metric_urn
            and mapping.source_schema == source_schema
            and mapping.valid_from <= moment
        ]

    def update_metric(self, metric_urn: str, patch: dict[str, Any]) -> MetricDefinition:
        """更新指标的非口径字段并原子写回 YAML；口径字段变更必须升版本号。

        口径字段（entity_type/aggregation/field/kind/metric_urn）不可原地覆盖，
        符合 metrics.yaml 中"口径变更必须升 metric_urn 版本号"的约束。
        """
        metric = self._metrics.get(metric_urn)
        if metric is None:
            raise ContractViolationError(f"指标不存在: {metric_urn}")

        guarded = {"metric_urn", "kind", "entity_type", "aggregation", "field"}
        forbidden = sorted(guarded.intersection(patch))
        if forbidden:
            raise ContractViolationError(
                "口径字段不可原地修改，必须升 metric_urn 版本: " + ", ".join(forbidden)
            )

        editable = {"display_name", "aliases", "unit", "confidence", "claim_template"}
        unknown = sorted(set(patch) - editable)
        if unknown:
            raise ContractViolationError("不支持的字段: " + ", ".join(unknown))

        try:
            updated = MetricDefinition.model_validate(
                metric.model_copy(update=patch).model_dump()
            )
        except ValidationError as exc:
            raise ContractViolationError(f"指标字段取值无效: {exc}") from exc

        path = self._dir / "metrics.yaml"
        with path.open(encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        for index, item in enumerate(document["metrics"]):
            if item["metric_urn"] == metric_urn:
                document["metrics"][index] = updated.model_dump(mode="json")
                break
        else:
            raise ContractViolationError(f"YAML 中找不到指标: {metric_urn}")

        temporary = path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, path)

        self._metrics[metric_urn] = updated
        return updated
