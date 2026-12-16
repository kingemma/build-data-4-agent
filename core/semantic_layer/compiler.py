"""确定性语义编译器：查询 → 意图计划 → join 路径 → 参数化 AST → 本体校验 → 受控执行。

LLM 不进入关键路径；别名仅作为候选提示，消歧由本体规则与实体线索决定，
仍无法唯一确定时 fail-closed 返回 AMBIGUOUS_QUERY。同一输入始终产出同一计划哈希。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field

from core.errors import ContractViolationError, PlatformError
from core.infra.paths import default_data_dir
from core.models import UnifiedEvent
from core.semantic_layer.models import MetricDefinition
from core.semantic_layer.ontology import (
    DimensionDefinition,
    JoinPathStep,
    MetricView,
    metric_family,
)
from core.semantic_layer.payload_store import PayloadStore
from core.semantic_layer.repository import SemanticRepository
from core.security.limits import enforce_ast_limits

VALIDITY_WINDOW = timedelta(days=1)


class ScanNode(BaseModel):
    kind: Literal["scan"] = "scan"
    entity_type: str
    payload_schema: str
    source_field: str
    asset_ref: str | None = None


class JoinNode(BaseModel):
    kind: Literal["join"] = "join"
    relation: str
    from_entity: str
    to_entity: str
    left_field: str
    right_field: str
    join_type: str


class FilterNode(BaseModel):
    kind: Literal["filter"] = "filter"
    field: str
    operator: Literal["eq"] = "eq"
    value_param: str


class AggregateNode(BaseModel):
    kind: Literal["aggregate"] = "aggregate"
    metric_urn: str
    aggregation: str
    field: str
    unit: str


class GroupByNode(BaseModel):
    kind: Literal["group_by"] = "group_by"
    dimensions: list[str]


class OrderByNode(BaseModel):
    kind: Literal["order_by"] = "order_by"
    keys: list[str]


class LimitNode(BaseModel):
    kind: Literal["limit"] = "limit"
    value_param: str


ASTNode = Annotated[
    Union[ScanNode, JoinNode, FilterNode, AggregateNode, GroupByNode, OrderByNode, LimitNode],
    Field(discriminator="kind"),
]


class QueryAST(BaseModel):
    schema_version: Literal["v1"] = "v1"
    metric_urn: str
    entity_type: str
    nodes: list[ASTNode]
    parameters: dict[str, Any] = Field(default_factory=dict)


class QueryFilter(BaseModel):
    field: str
    value: str
    dimension: str


class ValidationResult(BaseModel):
    rule_id: str
    passed: bool
    detail: str = ""


class IntentPlan(BaseModel):
    plan_id: str = ""
    plan_hash: str = ""
    query: str
    normalized_query: str
    action: dict[str, Any]
    entity_type: str
    metric_urn: str
    dimensions: list[str] = Field(default_factory=list)
    dimension_fields: dict[str, str] = Field(default_factory=dict)
    filters: list[QueryFilter] = Field(default_factory=list)
    join_path: list[JoinPathStep] = Field(default_factory=list)
    views: list[str] = Field(default_factory=list)
    matched_view: str | None = None
    ontology_version: str
    validations: list[ValidationResult] = Field(default_factory=list)
    ast: QueryAST
    explanation: list[str] = Field(default_factory=list)
    as_of: str

    def canonical_payload(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        data.pop("plan_id", None)
        data.pop("plan_hash", None)
        return data

    def canonical_json(self) -> str:
        return json.dumps(
            self.canonical_payload(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    def finalize(self) -> IntentPlan:
        payload = self.canonical_payload()
        canonical = self.canonical_json()
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return self.model_copy(
            update={"plan_hash": digest, "plan_id": f"plan-{digest[:16]}"}
        )


def normalize_query(query: str) -> str:
    return " ".join(query.strip().split()).lower()


class SemanticCompiler:
    """仅依赖声明式语义仓库的确定性编译器。"""

    def __init__(self, repository: SemanticRepository) -> None:
        self._repository = repository

    @property
    def repository(self) -> SemanticRepository:
        return self._repository

    def compile_optional(
        self,
        query: str,
        *,
        as_of: datetime | None = None,
        scopes: set[str] | None = None,
        dimensions: list[str] | None = None,
        filters: list[QueryFilter] | None = None,
        limit: int | None = None,
    ) -> IntentPlan | None:
        metric = self._repository.resolve_metric(query)
        if metric is None:
            return None
        return self._compile(
            query,
            metric,
            as_of=as_of,
            scopes=scopes,
            dimensions=dimensions,
            filters=filters,
            limit=limit,
        )

    def compile(
        self,
        query: str,
        *,
        as_of: datetime | None = None,
        scopes: set[str] | None = None,
        dimensions: list[str] | None = None,
        filters: list[QueryFilter] | None = None,
        limit: int | None = None,
    ) -> IntentPlan:
        plan = self.compile_optional(
            query,
            as_of=as_of,
            scopes=scopes,
            dimensions=dimensions,
            filters=filters,
            limit=limit,
        )
        if plan is None:
            raise PlatformError(
                f"无法将查询解析为本体指标: {query}",
                code="UNRESOLVED_METRIC",
            )
        return plan

    def _compile(
        self,
        query: str,
        metric: MetricDefinition,
        *,
        as_of: datetime | None,
        scopes: set[str] | None,
        dimensions: list[str] | None,
        filters: list[QueryFilter] | None = None,
        limit: int | None = None,
    ) -> IntentPlan:
        repository = self._repository
        ontology = repository.ontology
        moment = (as_of or datetime.now(timezone.utc)).astimezone(timezone.utc)
        normalized = normalize_query(query)
        lowered = normalized

        entity = ontology.entity(metric.entity_type)
        if entity is None:
            raise PlatformError(
                f"指标 {metric.metric_urn} 的实体 {metric.entity_type} 不在本体中",
                code="ONTOLOGY_VALIDATION_FAILED",
            )

        mappings = repository.mappings_for_metric(metric.metric_urn, moment)
        selected_dimensions = self._select_dimensions(query, lowered, dimensions)
        matched_view = self._matched_view(query)
        if matched_view is not None and not selected_dimensions:
            selected_dimensions = [
                name for name in matched_view.dimensions if repository.dimension(name)
            ]
        parsed_views = repository.views_for_metric(metric.metric_urn, scopes)

        join_path = self._resolve_join_paths(metric, selected_dimensions)
        filters = self._merge_filters(metric, query, filters)
        action = self._select_action(metric, lowered, selected_dimensions)

        effective_limit = 100 if limit is None else limit
        if isinstance(effective_limit, bool) or not isinstance(effective_limit, int):
            raise PlatformError("limit 必须为整数", code="AST_LIMIT_INVALID")
        if effective_limit <= 0:
            raise PlatformError("limit 必须为正整数", code="AST_LIMIT_INVALID")
        if effective_limit > 1000:
            raise PlatformError(
                f"limit {effective_limit} 超过上限 1000", code="AST_LIMIT_EXCEEDED"
            )

        validations = self._validate(
            metric=metric,
            selected_dimensions=selected_dimensions,
            mappings=mappings,
            join_path=join_path,
        )
        failed = [item for item in validations if not item.passed]
        if failed:
            detail = "; ".join(f"{item.rule_id}: {item.detail}" for item in failed)
            raise PlatformError(
                f"本体校验失败: {detail}",
                code="ONTOLOGY_VALIDATION_FAILED",
            )
        if not mappings:
            raise ContractViolationError(
                f"指标 {metric.metric_urn} 在 {moment.isoformat()} 无有效字段映射"
            )

        mapping = mappings[0]
        parameters: dict[str, Any] = {
            "limit": effective_limit,
            "as_of": moment.isoformat().replace("+00:00", "Z"),
            "metric_urn": metric.metric_urn,
            "metric_field": mapping.source_field,
        }
        nodes: list[Any] = [
            ScanNode(
                entity_type=metric.entity_type,
                payload_schema=mapping.source_schema,
                source_field=mapping.source_field,
                asset_ref=mapping.asset_ref,
            )
        ]
        for step in join_path:
            nodes.append(
                JoinNode(
                    relation=step.relation,
                    from_entity=step.from_entity,
                    to_entity=step.to_entity,
                    left_field=step.left_field,
                    right_field=step.right_field,
                    join_type=step.join_type,
                )
            )
        for index, clause in enumerate(filters):
            param = f"filter_{index}"
            parameters[param] = clause.value
            nodes.append(FilterNode(field=clause.field, value_param=param))
        nodes.append(
            AggregateNode(
                metric_urn=metric.metric_urn,
                aggregation=metric.aggregation,
                field=mapping.source_field,
                unit=metric.unit,
            )
        )
        if selected_dimensions:
            nodes.append(GroupByNode(dimensions=list(selected_dimensions)))
        nodes.append(
            OrderByNode(keys=["group"] if selected_dimensions else ["metric"])
        )
        nodes.append(LimitNode(value_param="limit"))

        ast = QueryAST(
            metric_urn=metric.metric_urn,
            entity_type=metric.entity_type,
            nodes=nodes,
            parameters=parameters,
        )
        enforce_ast_limits(ast)
        dimension_fields = {
            name: repository.dimension(name).source_field
            for name in selected_dimensions
            if repository.dimension(name) is not None
        }
        explanation = [
            f"规范化查询: {normalized}",
            f"候选指标提示: {[item.metric_urn for item in repository.metric_candidates(query)]}",
            f"确定性解析指标: {metric.display_name} ({metric.metric_urn})，实体 {entity.display_name}({entity.entity_type})",
            f"本体版本: {ontology.version}，命中规则与校验: {[item.rule_id for item in validations]}",
            f"动作: {action.name} ({action.operation})",
            f"维度: {selected_dimensions or []}，过滤: {[item.model_dump() for item in filters]}",
            f"join 路径: {[step.relation for step in join_path] or []}",
            f"AST 节点: {[node.kind for node in nodes]}",
        ]
        plan = IntentPlan(
            query=query,
            normalized_query=normalized,
            action=action.model_dump(mode="json"),
            entity_type=metric.entity_type,
            metric_urn=metric.metric_urn,
            dimensions=selected_dimensions,
            dimension_fields=dimension_fields,
            filters=filters,
            join_path=join_path,
            views=[view.view_urn for view in parsed_views],
            matched_view=matched_view.view_urn if matched_view else None,
            ontology_version=ontology.version,
            validations=validations,
            ast=ast,
            explanation=explanation,
            as_of=moment.isoformat(),
        )
        return plan.finalize()

    def _select_dimensions(
        self, query: str, lowered: str, explicit: list[str] | None
    ) -> list[str]:
        repository = self._repository
        if explicit is not None:
            unknown = [name for name in explicit if repository.dimension(name) is None]
            if unknown:
                raise PlatformError(
                    f"未知维度: {', '.join(unknown)}", code="DIMENSION_NOT_FOUND"
                )
            ordered = [
                dimension.name
                for dimension in repository.dimensions
                if dimension.name in explicit
            ]
            return ordered
        selected: list[str] = []
        for dimension in repository.dimensions:
            hints = [dimension.name, dimension.display_name]
            if any(hint and hint.lower() in lowered for hint in hints if len(hint) >= 2):
                selected.append(dimension.name)
        return selected

    def _matched_view(self, query: str) -> MetricView | None:
        lowered = normalize_query(query)
        matches = []
        for view in self._repository.views:
            tokens = [
                view.display_name.lower(),
                view.view_urn.rsplit(":", 2)[1].lower(),
            ]
            if any(token and token in lowered for token in tokens):
                matches.append(view)
        if not matches:
            return None
        return sorted(matches, key=lambda view: view.view_urn)[-1]

    def _resolve_join_paths(
        self, metric: MetricDefinition, dimensions: list[str]
    ) -> list[JoinPathStep]:
        repository = self._repository
        ontology = repository.ontology
        steps: list[JoinPathStep] = []
        seen: set[tuple[str, str, str]] = set()
        for name in dimensions:
            dimension = repository.dimension(name)
            if dimension is None:
                continue
            if dimension.entity_type in ("*", metric.entity_type):
                continue
            path = self._find_path(dimension.entity_type, metric.entity_type)
            if not path:
                raise PlatformError(
                    f"维度 {name} 的实体 {dimension.entity_type} 无法通过本体关系 join 到 "
                    f"{metric.entity_type}",
                    code="JOIN_PATH_NOT_FOUND",
                )
            for step in path:
                key = (step.relation, step.from_entity, step.to_entity)
                if key in seen:
                    continue
                seen.add(key)
                steps.append(step)
        return steps

    def _find_path(self, start: str, target: str) -> list[JoinPathStep]:
        """确定性 BFS：按关系名排序遍历本体关系，返回无向最短 join 路径。"""
        if start == target:
            return []
        ontology = self._repository.ontology
        adjacency: dict[str, list[tuple[str, JoinPathStep]]] = {}
        for relation in sorted(ontology.relations, key=lambda item: item.name):
            forward = JoinPathStep(
                relation=relation.name,
                from_entity=relation.from_entity,
                to_entity=relation.to_entity,
                left_field=relation.left_field,
                right_field=relation.right_field,
                join_type=relation.join_type,
            )
            backward = JoinPathStep(
                relation=relation.name,
                from_entity=relation.to_entity,
                to_entity=relation.from_entity,
                left_field=relation.right_field,
                right_field=relation.left_field,
                join_type=relation.join_type,
            )
            adjacency.setdefault(relation.from_entity, []).append(
                (relation.to_entity, forward)
            )
            adjacency.setdefault(relation.to_entity, []).append(
                (relation.from_entity, backward)
            )

        queue: list[tuple[str, list[JoinPathStep]]] = [(start, [])]
        visited: set[str] = {start}
        while queue:
            node, path = queue.pop(0)
            for neighbour, step in sorted(
                adjacency.get(node, []), key=lambda item: item[1].relation
            ):
                if neighbour in visited:
                    continue
                next_path = [*path, step]
                if neighbour == target:
                    return next_path
                visited.add(neighbour)
                queue.append((neighbour, next_path))
        return []

    def _extract_filters(
        self, metric: MetricDefinition, query: str
    ) -> list[QueryFilter]:
        lowered = normalize_query(query)
        filters: list[QueryFilter] = []
        for dimension in self._repository.dimensions:
            if dimension.kind != "categorical":
                continue
            if dimension.entity_type not in ("*", metric.entity_type):
                continue
            for value in dimension.allowed_values:
                if value and value.lower() in lowered:
                    filters.append(
                        QueryFilter(
                            field=dimension.source_field,
                            value=value,
                            dimension=dimension.name,
                        )
                    )
        return sorted(filters, key=lambda item: (item.dimension, item.value))

    def _merge_filters(
        self,
        metric: MetricDefinition,
        query: str,
        explicit: list[QueryFilter] | None,
    ) -> list[QueryFilter]:
        """合并查询文本提取的过滤与调用方显式过滤（钻取用）；显式过滤校验维度存在且可 join。"""
        extracted = self._extract_filters(metric, query)
        if not explicit:
            return extracted
        merged: dict[tuple[str, str], QueryFilter] = {
            (item.dimension, item.value): item for item in extracted
        }
        for item in explicit:
            dimension = self._repository.dimension(item.dimension)
            if dimension is None:
                raise PlatformError(
                    f"未知过滤维度: {item.dimension}", code="DIMENSION_NOT_FOUND"
                )
            if dimension.entity_type not in ("*", metric.entity_type):
                if not self._find_path(dimension.entity_type, metric.entity_type):
                    raise PlatformError(
                        f"过滤维度 {item.dimension} 无法 join 到 {metric.entity_type}",
                        code="JOIN_PATH_NOT_FOUND",
                    )
            value = str(item.value)
            merged[(item.dimension, value)] = QueryFilter(
                field=dimension.source_field,
                value=value,
                dimension=item.dimension,
            )
        return sorted(merged.values(), key=lambda entry: (entry.dimension, entry.value))

    def _select_action(
        self, metric: MetricDefinition, lowered: str, dimensions: list[str]
    ) -> Any:
        ontology = self._repository.ontology
        if not ontology.actions:
            raise PlatformError("本体未声明任何动作", code="ONTOLOGY_ACTION_DENIED")
        matched = []
        for action in ontology.actions:
            if action.dimensions_required and not dimensions:
                continue
            if any(keyword and keyword.lower() in lowered for keyword in action.keywords):
                matched.append(action)
        if any(action.operation == "trend" for action in matched):
            chosen = next(action for action in matched if action.operation == "trend")
        elif dimensions and ontology.actions_for_operation("aggregate_by_dimension"):
            chosen = ontology.actions_for_operation("aggregate_by_dimension")
        elif matched:
            chosen = sorted(matched, key=lambda item: item.name)[0]
        else:
            chosen = ontology.actions_for_operation("aggregate") or ontology.actions[0]
        if chosen is None:
            chosen = ontology.actions[0]
        if chosen.metric_urns:
            family = metric_family(metric.metric_urn)
            allowed = {
                metric_family(urn) for urn in chosen.metric_urns
            } | set(chosen.metric_urns)
            if metric.metric_urn not in allowed and family not in allowed:
                raise PlatformError(
                    f"动作 {chosen.name} 不允许访问指标 {metric.metric_urn}",
                    code="ONTOLOGY_ACTION_DENIED",
                )
        return chosen

    def _validate(
        self,
        *,
        metric: MetricDefinition,
        selected_dimensions: list[str],
        mappings: list[Any],
        join_path: list[JoinPathStep],
    ) -> list[ValidationResult]:
        repository = self._repository
        ontology = repository.ontology
        results: list[ValidationResult] = []
        entity = ontology.entity(metric.entity_type)
        family = metric_family(metric.metric_urn)
        for rule in ontology.rules:
            if rule.kind != "validation":
                continue
            required = rule.condition.get("require")
            if required == "field_mapping":
                results.append(
                    ValidationResult(
                        rule_id=rule.id,
                        passed=bool(mappings),
                        detail=f"mappings={len(mappings)}",
                    )
                )
            elif required == "entity_binding":
                bound = entity is not None and any(
                    metric_family(urn) == family for urn in entity.metric_urns
                )
                results.append(
                    ValidationResult(
                        rule_id=rule.id,
                        passed=bound,
                        detail=f"entity={entity.entity_type if entity else None}",
                    )
                )
            elif required == "join_path":
                ok = True
                detail = "dimensions=" + ",".join(selected_dimensions)
                for name in selected_dimensions:
                    dimension = repository.dimension(name)
                    if dimension is None:
                        ok = False
                        detail = f"未知维度 {name}"
                        break
                    if dimension.entity_type in ("*", metric.entity_type):
                        continue
                    if not any(
                        step.to_entity == metric.entity_type for step in join_path
                    ):
                        ok = False
                        detail = f"维度 {name} 缺少 join 路径"
                        break
                results.append(
                    ValidationResult(rule_id=rule.id, passed=ok, detail=detail)
                )
        return results


class ControlledQueryExecutor:
    """只执行本体编译产物 AST 的受控执行器，不支持任意 SQL/表达式。"""

    def __init__(
        self, repository: SemanticRepository, payload_store: PayloadStore
    ) -> None:
        self._repository = repository
        self._payload_store = payload_store

    async def execute(
        self, plan: IntentPlan, events: list[UnifiedEvent]
    ) -> list[dict[str, Any]]:
        repository = self._repository
        metric = repository.metric(plan.metric_urn)
        if metric is None:
            raise PlatformError(
                f"计划引用的指标不存在: {plan.metric_urn}", code="UNKNOWN_METRIC"
            )
        ast_limits = enforce_ast_limits(plan.ast)
        aggregate_node = next(
            (node for node in plan.ast.nodes if getattr(node, "kind", "") == "aggregate"),
            None,
        )
        if aggregate_node is None:
            raise ContractViolationError("查询计划缺少 aggregate 节点")
        field = aggregate_node.field

        rows: list[dict[str, Any]] = []
        for event in sorted(
            (item for item in events if item.entity_ref.type == metric.entity_type),
            key=lambda item: (item.event_time, item.event_id),
        ):
            try:
                payload = await self._payload_store.load(event.payload_ref)
            except KeyError:
                continue
            rows.append({"event": event, "payload": payload, "extras": []})

        for step in reversed(plan.join_path):
            related_events = sorted(
                (item for item in events if item.entity_ref.type == step.from_entity),
                key=lambda item: (item.event_time, item.event_id),
            )
            index: dict[Any, list[dict[str, Any]]] = {}
            for related in related_events:
                try:
                    related_payload = await self._payload_store.load(related.payload_ref)
                except KeyError:
                    continue
                index.setdefault(related_payload.get(step.left_field), []).append(
                    related_payload
                )
            joined: list[dict[str, Any]] = []
            for row in rows:
                key = self._lookup(row, step.right_field)
                matches = index.get(key, []) if key is not None else []
                if not matches and step.join_type == "inner":
                    continue
                row = {**row, "extras": [*row["extras"], *matches]}
                joined.append(row)
            rows = joined

        for clause in plan.filters:
            rows = [
                row
                for row in rows
                if self._lookup(row, clause.field) == clause.value
            ]

        groups: dict[str, dict[str, Any]] = {}
        for row in rows:
            group: dict[str, str] = {}
            for name in plan.dimensions:
                dimension = repository.dimension(name)
                if dimension is None:
                    raise ContractViolationError(f"未知维度: {name}")
                if dimension.kind == "time":
                    value = row["event"].event_time.astimezone(timezone.utc).date().isoformat()
                else:
                    raw = self._lookup(row, dimension.source_field)
                    value = "null" if raw is None else str(raw)
                group[name] = value
            key = json.dumps(group, sort_keys=True, ensure_ascii=False)
            bucket = groups.setdefault(key, {"group": group, "rows": []})
            bucket["rows"].append(row)

        result: list[dict[str, Any]] = []
        for key in sorted(groups):
            bucket = groups[key]
            bucket_rows = bucket["rows"]
            value = self._aggregate(
                metric, [row["payload"] for row in bucket_rows], field
            )
            result.append(
                {
                    "group": bucket["group"],
                    "value": value,
                    "event_ids": [row["event"].event_id for row in bucket_rows],
                }
            )
        return result[: ast_limits["limit"]]

    @staticmethod
    def _lookup(row: dict[str, Any], field: str) -> Any:
        if field in row["payload"]:
            return row["payload"].get(field)
        for extra in row["extras"]:
            if field in extra:
                return extra.get(field)
        return None

    @staticmethod
    def _aggregate(
        metric: MetricDefinition, payloads: list[dict[str, Any]], field: str
    ) -> float:
        if metric.aggregation == "count":
            return float(
                sum(1 for payload in payloads if payload.get(field) is not None)
            )
        if metric.aggregation == "sum":
            return float(
                sum(
                    float(payload[field])
                    for payload in payloads
                    if field in payload and payload[field] is not None
                )
            )
        present = [payload.get(field) for payload in payloads if field in payload]
        if not present:
            return 0.0
        return float(sum(1 for value in present if value) / len(present))


class SemanticPlanStore:
    """语义计划持久化：可解释、可审计、可回放；按 tenant 隔离。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = (
            Path(path) if path is not None else default_data_dir() / "semantic_plans.json"
        )
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._write({"plans": {}})

    def _read(self) -> dict[str, Any]:
        with self._path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def _write(self, document: dict[str, Any]) -> None:
        temporary = self._path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False)
        os.replace(temporary, self._path)

    def save(
        self,
        plan: IntentPlan,
        *,
        tenant: str,
        subject: str,
        result: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        document = self._read()
        existing = document["plans"].get(plan.plan_id)
        now = datetime.now(timezone.utc).isoformat()
        record = existing or {
            "plan_id": plan.plan_id,
            "tenant": tenant,
            "subject": subject,
            "query": plan.query,
            "created_at": now,
            "plan": plan.model_dump(mode="json"),
            "executions": [],
        }
        if result is not None:
            record["executions"].append(
                {
                    "executed_at": now,
                    "subject": subject,
                    "rows": len(result),
                    "result": result,
                }
            )
        document["plans"][plan.plan_id] = record
        self._write(document)
        return record

    def get(self, plan_id: str, *, tenant: str) -> dict[str, Any] | None:
        record = self._read()["plans"].get(plan_id)
        if record is None or record.get("tenant") != tenant:
            return None
        return record

    def list(self, *, tenant: str) -> list[dict[str, Any]]:
        records = [
            record
            for record in self._read()["plans"].values()
            if record.get("tenant") == tenant
        ]
        return sorted(records, key=lambda item: item.get("created_at", ""))
