"""本体、维度与指标视图模型：声明式定义 + 确定性校验。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from core.errors import ContractViolationError
from core.semantic_layer.models import MetricDefinition

Operation = Literal["aggregate", "aggregate_by_dimension", "trend"]
JOIN_TYPES = {"left", "inner"}


class OntologyAttribute(BaseModel):
    name: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    data_type: Literal["string", "decimal", "integer", "boolean", "datetime"]
    source_field: str = Field(min_length=1)
    description: str = ""


class OntologyEntity(BaseModel):
    entity_type: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    id_field: str = Field(min_length=1)
    description: str = ""
    keywords: list[str] = Field(default_factory=list)
    metric_urns: list[str] = Field(default_factory=list)
    attributes: list[OntologyAttribute] = Field(default_factory=list)


class OntologyRelation(BaseModel):
    name: str = Field(min_length=1)
    from_entity: str = Field(min_length=1)
    to_entity: str = Field(min_length=1)
    left_field: str = Field(min_length=1)
    right_field: str = Field(min_length=1)
    join_type: Literal["left", "inner"] = "left"
    cardinality: Literal["one_to_one", "one_to_many", "many_to_one", "many_to_many"] = (
        "many_to_one"
    )
    description: str = ""


class OntologyRule(BaseModel):
    id: str = Field(min_length=1)
    kind: Literal["disambiguation", "validation"]
    description: str = ""
    scope: str = "query"
    when: dict[str, Any] = Field(default_factory=dict)
    then: dict[str, Any] = Field(default_factory=dict)
    condition: dict[str, Any] = Field(default_factory=dict)


class OntologyAction(BaseModel):
    name: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    operation: Operation
    description: str = ""
    keywords: list[str] = Field(default_factory=list)
    metric_urns: list[str] = Field(default_factory=list)
    required_scopes: list[str] = Field(default_factory=list)
    dimensions_required: bool = False


class OntologyDefinition(BaseModel):
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    description: str = ""
    entities: list[OntologyEntity]
    relations: list[OntologyRelation] = Field(default_factory=list)
    rules: list[OntologyRule] = Field(default_factory=list)
    actions: list[OntologyAction] = Field(default_factory=list)

    def entity(self, entity_type: str) -> OntologyEntity | None:
        for entity in self.entities:
            if entity.entity_type == entity_type:
                return entity
        return None

    def actions_for_operation(self, operation: str) -> OntologyAction | None:
        for action in self.actions:
            if action.operation == operation:
                return action
        return None


class JoinPathStep(BaseModel):
    relation: str = Field(min_length=1)
    from_entity: str = Field(min_length=1)
    to_entity: str = Field(min_length=1)
    left_field: str = Field(min_length=1)
    right_field: str = Field(min_length=1)
    join_type: Literal["left", "inner"] = "left"


class DimensionDefinition(BaseModel):
    name: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    entity_type: str = Field(min_length=1)
    source_field: str = Field(min_length=1)
    kind: Literal["categorical", "time"] = "categorical"
    allowed_values: list[str] = Field(default_factory=list)
    description: str = ""


class MetricView(BaseModel):
    view_urn: str = Field(pattern=r"^urn:view:[a-z0-9_]+:v[0-9]+$")
    display_name: str = Field(min_length=1)
    description: str = ""
    metrics: list[str] = Field(min_length=1)
    dimensions: list[str] = Field(default_factory=list)
    scopes: list[str] = Field(default_factory=list)


class ViewsDocument(BaseModel):
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    description: str = ""
    dimensions: list[DimensionDefinition] = Field(default_factory=list)
    views: list[MetricView] = Field(default_factory=list)


def validate_ontology(
    document: dict[str, Any], metrics: dict[str, MetricDefinition]
) -> OntologyDefinition:
    """本体声明校验：实体/属性/关系/规则/动作必须与指标 URN 自洽。"""
    try:
        ontology = OntologyDefinition.model_validate(document)
    except ValidationError as exc:
        raise ContractViolationError(f"本体定义无效: {exc}") from exc

    entity_types: set[str] = set()
    for entity in ontology.entities:
        if entity.entity_type in entity_types:
            raise ContractViolationError(f"本体实体重复: {entity.entity_type}")
        entity_types.add(entity.entity_type)
        attribute_names = [attribute.name for attribute in entity.attributes]
        if len(attribute_names) != len(set(attribute_names)):
            raise ContractViolationError(f"实体 {entity.entity_type} 存在重复属性")
        if entity.id_field and entity.attributes and entity.id_field not in attribute_names:
            raise ContractViolationError(
                f"实体 {entity.entity_type} 的 id_field 未在 attributes 中声明"
            )
        for urn in entity.metric_urns:
            metric = metrics.get(urn)
            if metric is None:
                raise ContractViolationError(
                    f"本体实体 {entity.entity_type} 引用了不存在的指标: {urn}"
                )
            if metric.entity_type != entity.entity_type:
                raise ContractViolationError(
                    f"本体实体 {entity.entity_type} 与指标 {urn} 的 entity_type 不一致"
                )

    relation_names: set[str] = set()
    for relation in ontology.relations:
        if relation.name in relation_names:
            raise ContractViolationError(f"本体关系重复: {relation.name}")
        relation_names.add(relation.name)
        if relation.from_entity not in entity_types or relation.to_entity not in entity_types:
            raise ContractViolationError(
                f"本体关系 {relation.name} 引用了未声明实体"
            )
        if relation.join_type not in JOIN_TYPES:
            raise ContractViolationError(f"本体关系 {relation.name} 的 join_type 无效")

    rule_ids: set[str] = set()
    for rule in ontology.rules:
        if rule.id in rule_ids:
            raise ContractViolationError(f"本体规则重复: {rule.id}")
        rule_ids.add(rule.id)
        if rule.kind == "disambiguation":
            target = rule.then.get("metric_urn")
            if not isinstance(target, str) or target not in metrics:
                raise ContractViolationError(
                    f"消歧规则 {rule.id} 的目标指标不存在: {target}"
                )
        if rule.kind == "validation":
            required = rule.condition.get("require")
            if required not in {"field_mapping", "entity_binding", "join_path"}:
                raise ContractViolationError(
                    f"校验规则 {rule.id} 的 condition.require 无效: {required}"
                )

    action_names: set[str] = set()
    for action in ontology.actions:
        if action.name in action_names:
            raise ContractViolationError(f"本体动作重复: {action.name}")
        action_names.add(action.name)
        for urn in action.metric_urns:
            if urn not in metrics:
                raise ContractViolationError(
                    f"本体动作 {action.name} 引用了不存在的指标: {urn}"
                )
    return ontology


def validate_views(
    document: dict[str, Any], metrics: dict[str, MetricDefinition]
) -> ViewsDocument:
    """视图/维度校验：指标存在、维度存在且实体绑定一致。"""
    try:
        views = ViewsDocument.model_validate(document)
    except ValidationError as exc:
        raise ContractViolationError(f"视图定义无效: {exc}") from exc

    dimension_names: set[str] = set()
    for dimension in views.dimensions:
        if dimension.name in dimension_names:
            raise ContractViolationError(f"维度重复: {dimension.name}")
        dimension_names.add(dimension.name)
        if dimension.kind == "time":
            continue
        if dimension.entity_type != "*" and dimension.entity_type not in {
            metric.entity_type for metric in metrics.values()
        }:
            raise ContractViolationError(
                f"维度 {dimension.name} 引用了不存在的实体: {dimension.entity_type}"
            )

    view_urns: set[str] = set()
    for view in views.views:
        if view.view_urn in view_urns:
            raise ContractViolationError(f"视图重复: {view.view_urn}")
        view_urns.add(view.view_urn)
        for urn in view.metrics:
            if urn not in metrics:
                raise ContractViolationError(
                    f"视图 {view.view_urn} 引用了不存在的指标: {urn}"
                )
        for name in view.dimensions:
            if name not in dimension_names:
                raise ContractViolationError(
                    f"视图 {view.view_urn} 引用了不存在的维度: {name}"
                )
    return views


def metric_family(metric_urn: str) -> str:
    """去掉版本后缀的指标族名：urn:metric:order_count:v1 -> urn:metric:order_count。"""
    head, _, tail = metric_urn.rpartition(":")
    if tail.startswith("v") and tail[1:].isdigit():
        return head
    return metric_urn


def version_number(urn: str) -> int:
    _, _, tail = urn.rpartition(":v")
    return int(tail) if tail.isdigit() else 0
