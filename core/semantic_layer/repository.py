"""加载并查询声明式语义定义。口径变更通过升版本 / 新增映射行实现。"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from core.errors import AmbiguousQueryError, ContractViolationError
from core.semantic_layer.models import EntityDefinition, FieldMapping, MetricDefinition
from core.semantic_layer.ontology import (
    DimensionDefinition,
    MetricView,
    OntologyDefinition,
    ViewsDocument,
    metric_family,
    validate_ontology,
    validate_views,
    version_number,
)

SEMANTICS_DIR = Path(__file__).resolve().parent.parent.parent / "semantics"
SYSTEM_METRIC_URN = "urn:metric:event_observed:v1"


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _atomic_write_yaml(path: Path, document: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
    os.replace(temporary, path)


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

        ontology_raw = self._load("ontology.yaml")
        self._ontology = validate_ontology(ontology_raw, self._metrics)
        for entity_type in self._entities:
            if self._ontology.entity(entity_type) is None:
                raise ContractViolationError(f"本体缺少实体定义: {entity_type}")
        views_raw = self._load("views.yaml")
        self._views_document = validate_views(views_raw, self._metrics)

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
    def all_metrics(self) -> list[MetricDefinition]:
        return sorted(self._metrics.values(), key=lambda metric: metric.metric_urn)

    @property
    def system_metric(self) -> MetricDefinition:
        return self._metrics[SYSTEM_METRIC_URN]

    @property
    def mappings(self) -> list[FieldMapping]:
        return list(self._mappings)

    @property
    def ontology(self) -> OntologyDefinition:
        return self._ontology

    @property
    def views_document(self) -> ViewsDocument:
        return self._views_document

    @property
    def views(self) -> list[MetricView]:
        return list(self._views_document.views)

    @property
    def dimensions(self) -> list[DimensionDefinition]:
        return list(self._views_document.dimensions)

    def entity(self, entity_type: str) -> EntityDefinition:
        return self._entities[entity_type]

    def metric(self, metric_urn: str) -> MetricDefinition | None:
        return self._metrics.get(metric_urn)

    def dimension(self, name: str) -> DimensionDefinition | None:
        for dimension in self._views_document.dimensions:
            if dimension.name == name:
                return dimension
        return None

    def metric_candidates(self, query: str) -> list[MetricDefinition]:
        """别名与展示名仅作为候选提示，返回确定性排序的候选指标列表。"""
        lowered = query.lower()
        candidates = []
        for metric in self._metrics.values():
            hints = [metric.display_name, *metric.aliases]
            if any(hint and hint.lower() in lowered for hint in hints):
                candidates.append(metric)
        return sorted(candidates, key=lambda metric: metric.metric_urn)

    def resolve_metric(self, query: str) -> MetricDefinition | None:
        """确定性指标解析：候选 → 本体消歧规则 → 实体线索 → 版本最高；仍歧义则 fail-closed。"""
        candidates = self.metric_candidates(query)
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        lowered = query.lower()
        for rule in self._ontology.rules:
            if rule.kind != "disambiguation":
                continue
            mentions = [str(item).lower() for item in rule.when.get("mentions", [])]
            terms = [str(item).lower() for item in rule.when.get("terms", [])]
            if mentions and not any(item in lowered for item in mentions):
                continue
            if terms and not any(item in lowered for item in terms):
                continue
            target = rule.then.get("metric_urn")
            chosen = self._metrics.get(str(target)) if target else None
            if chosen is not None and chosen in candidates:
                return chosen

        mentioned_entities = {
            entity.entity_type
            for entity in self._ontology.entities
            if any(
                keyword.lower() in lowered
                for keyword in [entity.display_name, *entity.keywords]
                if keyword
            )
        }
        if mentioned_entities:
            filtered = [
                metric
                for metric in candidates
                if metric.entity_type in mentioned_entities
            ]
            if len(filtered) == 1:
                return filtered[0]
            if filtered:
                candidates = filtered

        families: dict[str, list[MetricDefinition]] = {}
        for metric in candidates:
            families.setdefault(metric_family(metric.metric_urn), []).append(metric)
        if len(families) == 1:
            return max(
                candidates, key=lambda metric: version_number(metric.metric_urn)
            )

        suffixes = ", ".join(metric.metric_urn for metric in candidates)
        raise AmbiguousQueryError(
            f"查询存在多个候选指标，按本体无法唯一消歧: {suffixes}",
            candidates=[metric.metric_urn for metric in candidates],
        )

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

    def mappings_for_metric(
        self, metric_urn: str, at: datetime
    ) -> list[FieldMapping]:
        """返回指标在给定时刻有效且去重（按 source_schema, source_field）的映射。"""
        moment = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        seen: set[tuple[str, str]] = set()
        result: list[FieldMapping] = []
        for mapping in sorted(
            self._mappings, key=lambda item: (item.source_schema, item.source_field)
        ):
            if mapping.metric_urn != metric_urn or mapping.valid_from > moment:
                continue
            key = (mapping.source_schema, mapping.source_field)
            if key in seen:
                continue
            seen.add(key)
            result.append(mapping)
        return result

    def metric_versions(self, metric_urn: str) -> list[MetricDefinition]:
        family = metric_family(metric_urn)
        versions = [
            metric
            for metric in self._metrics.values()
            if metric_family(metric.metric_urn) == family
        ]
        return sorted(
            versions, key=lambda metric: version_number(metric.metric_urn), reverse=True
        )

    def views_for_metric(
        self, metric_urn: str, scopes: set[str] | None = None
    ) -> list[MetricView]:
        """返回覆盖该指标（按指标族匹配版本）且在给定 scopes 下可见的最新视图版本。"""
        family = metric_family(metric_urn)
        latest: dict[str, MetricView] = {}
        for view in self._views_document.views:
            covers = any(
                urn == metric_urn or metric_family(urn) == family for urn in view.metrics
            )
            if not covers:
                continue
            if scopes is not None and view.scopes and not set(view.scopes) & scopes:
                continue
            view_family = metric_family(view.view_urn)
            existing = latest.get(view_family)
            if existing is None or version_number(view.view_urn) > version_number(
                existing.view_urn
            ):
                latest[view_family] = view
        return sorted(latest.values(), key=lambda view: view.view_urn)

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

        _atomic_write_yaml(path, document)
        self._metrics[metric_urn] = updated
        return updated

    def create_metric_version(
        self, metric_urn: str, changes: dict[str, Any]
    ) -> MetricDefinition:
        """基于已有指标创建 vN+1 版本：口径变更的唯一合法路径，并复制有效映射。"""
        current = self._metrics.get(metric_urn)
        if current is None:
            raise ContractViolationError(f"指标不存在: {metric_urn}")
        next_version = version_number(metric_urn) + 1
        new_urn = f"{metric_family(metric_urn)}:v{next_version}"
        if new_urn in self._metrics:
            raise ContractViolationError(f"指标版本已存在: {new_urn}")

        allowed = {
            "metric_urn",
            "kind",
            "display_name",
            "aliases",
            "entity_type",
            "aggregation",
            "field",
            "unit",
            "confidence",
            "claim_template",
        }
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise ContractViolationError("不支持的字段: " + ", ".join(unknown))
        if "metric_urn" in changes and changes["metric_urn"] != new_urn:
            raise ContractViolationError(
                f"新版本 metric_urn 必须为 {new_urn}，不能原地覆盖或跳版本"
            )
        data = current.model_dump()
        data.update({key: value for key, value in changes.items() if key != "metric_urn"})
        data["metric_urn"] = new_urn
        try:
            created = MetricDefinition.model_validate(data)
        except ValidationError as exc:
            raise ContractViolationError(f"指标字段取值无效: {exc}") from exc
        if created.entity_type not in self._entities:
            raise ContractViolationError(f"实体不存在: {created.entity_type}")

        metrics_path = self._dir / "metrics.yaml"
        with metrics_path.open(encoding="utf-8") as handle:
            metrics_doc = yaml.safe_load(handle)
        metrics_doc["metrics"].append(created.model_dump(mode="json"))
        _atomic_write_yaml(metrics_path, metrics_doc)

        mappings_path = self._dir / "mappings.yaml"
        with mappings_path.open(encoding="utf-8") as handle:
            mappings_doc = yaml.safe_load(handle)
        now = datetime.now(timezone.utc)
        new_mappings: list[FieldMapping] = []
        for mapping in self._mappings:
            if mapping.metric_urn != metric_urn:
                continue
            cloned = FieldMapping(
                metric_urn=new_urn,
                source_schema=mapping.source_schema,
                source_field=created.field,
                entity_type=created.entity_type,
                transform=created.aggregation,
                confidence=mapping.confidence,
                valid_from=now,
                asset_ref=mapping.asset_ref,
            )
            mappings_doc["mappings"].append(cloned.model_dump(mode="json"))
            new_mappings.append(cloned)
        if new_mappings:
            _atomic_write_yaml(mappings_path, mappings_doc)

        self._metrics[created.metric_urn] = created
        self._mappings.extend(new_mappings)
        return created

    def publish_ontology(self, document: dict[str, Any]) -> OntologyDefinition:
        """发布新本体版本：版本号必须递增，历史版本快照归档且不可覆盖。"""
        ontology = validate_ontology(document, self._metrics)
        current_version = self._ontology.version
        if _version_tuple(ontology.version) <= _version_tuple(current_version):
            raise ContractViolationError(
                f"本体版本必须递增（当前 {current_version}，提交 {ontology.version}），禁止原地覆盖"
            )
        versions_dir = self._dir / "versions"
        versions_dir.mkdir(parents=True, exist_ok=True)
        snapshot = versions_dir / f"ontology-v{ontology.version}.yaml"
        if snapshot.exists():
            raise ContractViolationError(f"已发布本体版本不可覆盖: {ontology.version}")

        current_raw = self._load("ontology.yaml")
        archive = versions_dir / f"ontology-v{current_version}.yaml"
        if not archive.exists():
            _atomic_write_yaml(archive, current_raw)
        _atomic_write_yaml(self._dir / "ontology.yaml", ontology.model_dump(mode="json"))
        self._ontology = ontology
        return ontology

    def ontology_versions(self) -> list[dict[str, Any]]:
        """列出当前与归档的本体版本（按版本号升序）。"""
        versions_dir = self._dir / "versions"
        found: dict[str, bool] = {self._ontology.version: True}
        if versions_dir.exists():
            for path in sorted(versions_dir.glob("ontology-v*.yaml")):
                version = path.stem.removeprefix("ontology-v")
                found.setdefault(version, False)
        return [
            {"version": version, "active": active}
            for version, active in sorted(
                found.items(), key=lambda item: _version_tuple(item[0])
            )
        ]

    def ontology_version(self, version: str) -> OntologyDefinition | None:
        if version == self._ontology.version:
            return self._ontology
        path = self._dir / "versions" / f"ontology-v{version}.yaml"
        if not path.exists():
            return None
        with path.open(encoding="utf-8") as handle:
            return validate_ontology(yaml.safe_load(handle), self._metrics)

    def _write_views(self, document: dict[str, Any]) -> ViewsDocument:
        views = validate_views(document, self._metrics)
        path = self._dir / "views.yaml"
        _atomic_write_yaml(path, views.model_dump(mode="json"))
        self._views_document = views
        return views

    def _views_raw(self) -> dict[str, Any]:
        return self._views_document.model_dump(mode="json")

    def upsert_dimension(self, payload: dict[str, Any]) -> DimensionDefinition:
        document = self._views_raw()
        existing_index = next(
            (
                index
                for index, item in enumerate(document["dimensions"])
                if item["name"] == payload.get("name")
            ),
            None,
        )
        if existing_index is not None:
            current = document["dimensions"][existing_index]
            guarded = {"entity_type", "source_field", "kind"}
            forbidden = sorted(
                key for key in guarded if key in payload and payload[key] != current.get(key)
            )
            if forbidden:
                raise ContractViolationError(
                    "维度定义字段不可原地修改，必须新建维度: " + ", ".join(forbidden)
                )
            editable = {"display_name", "description", "allowed_values"}
            unknown = sorted(set(payload) - editable - {"name"})
            if unknown:
                raise ContractViolationError("不支持的字段: " + ", ".join(unknown))
            merged = {**current, **{k: v for k, v in payload.items() if k in editable}}
            document["dimensions"][existing_index] = merged
        else:
            document["dimensions"].append(payload)
        views = self._write_views(document)
        return next(
            item for item in views.dimensions if item.name == payload.get("name")
        )

    def upsert_view(self, payload: dict[str, Any]) -> MetricView:
        document = self._views_raw()
        existing_index = next(
            (
                index
                for index, item in enumerate(document["views"])
                if item["view_urn"] == payload.get("view_urn")
            ),
            None,
        )
        if existing_index is not None:
            current = document["views"][existing_index]
            guarded = {"metrics", "dimensions"}
            forbidden = sorted(
                key for key in guarded if key in payload and payload[key] != current.get(key)
            )
            if forbidden:
                raise ContractViolationError(
                    "视图口径变更必须升 view_urn 版本: " + ", ".join(forbidden)
                )
            editable = {"display_name", "description", "scopes"}
            unknown = sorted(set(payload) - editable - {"view_urn"})
            if unknown:
                raise ContractViolationError("不支持的字段: " + ", ".join(unknown))
            merged = {**current, **{k: v for k, v in payload.items() if k in editable}}
            document["views"][existing_index] = merged
        else:
            document["views"].append(payload)
        views = self._write_views(document)
        return next(
            item for item in views.views if item.view_urn == payload.get("view_urn")
        )

    def create_view_version(
        self, view_urn: str, changes: dict[str, Any]
    ) -> MetricView:
        """视图口径变更：升 view_urn 版本并保留旧版本历史。"""
        document = self._views_raw()
        current_index = next(
            (
                index
                for index, item in enumerate(document["views"])
                if item["view_urn"] == view_urn
            ),
            None,
        )
        if current_index is None:
            raise ContractViolationError(f"视图不存在: {view_urn}")
        current = document["views"][current_index]
        next_version = version_number(view_urn) + 1
        new_urn = f"{metric_family(view_urn)}:v{next_version}"
        if any(item["view_urn"] == new_urn for item in document["views"]):
            raise ContractViolationError(f"视图版本已存在: {new_urn}")
        allowed = {"view_urn", "display_name", "description", "metrics", "dimensions", "scopes"}
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise ContractViolationError("不支持的字段: " + ", ".join(unknown))
        if "view_urn" in changes and changes["view_urn"] != new_urn:
            raise ContractViolationError(
                f"新版本 view_urn 必须为 {new_urn}，不能跳版本或原地覆盖"
            )
        data = {**current, **{k: v for k, v in changes.items() if k != "view_urn"}}
        data["view_urn"] = new_urn
        data.pop("version", None)
        document["views"].append(data)
        views = self._write_views(document)
        return next(item for item in views.views if item.view_urn == new_urn)
