"""声明式数据管线模型：连接器、分层管线（ODS/DWD/DWS/DIM/ADS）、expectations、运行与 Bundle。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Any, Literal, Union

from pydantic import ConfigDict, Field, field_validator, model_validator

from core.models import SourceType, StrictModel, new_ulid
from core.pipeline.schedule import normalize_timezone, validate_cron


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}-{new_ulid()}"


_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"
_FORBIDDEN_SECRET_HINTS = (
    "password",
    "secret",
    "api_key",
    "apikey",
    "access_key",
    "credential",
    "private_key",
)


class LayerType(StrEnum):
    ODS = "ods"
    DWD = "dwd"
    DWS = "dws"
    DIM = "dim"
    ADS = "ads"


class ConnectorType(StrEnum):
    VOLUME = "volume"
    FILE = "file"
    HTTP = "http"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class TriggerType(StrEnum):
    MANUAL = "manual"
    SCHEDULED = "scheduled"
    DAG = "dag"


class ExpectationType(StrEnum):
    NOT_NULL = "not_null"
    UNIQUE = "unique"
    RANGE = "range"
    REGEX = "regex"
    ACCEPTED_VALUES = "accepted_values"
    ROW_COUNT = "row_count"
    FRESHNESS = "freshness"


class ExpectationSeverity(StrEnum):
    WARN = "warn"
    FAIL = "fail"


class ScheduleSpec(StrictModel):
    cron: str = Field(min_length=1)
    timezone: str = "UTC"
    enabled: bool = True

    @field_validator("cron")
    @classmethod
    def _valid_cron(cls, value: str) -> str:
        return validate_cron(value)

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        return normalize_timezone(value)


class ConnectorDefinition(StrictModel):
    connector_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    name: str = Field(min_length=1, max_length=256)
    description: str = ""
    type: ConnectorType
    source_type: SourceType = SourceType.BUSINESS_SYSTEM
    config: dict[str, Any] = Field(default_factory=dict)
    revision: int = Field(default=1, ge=1)
    tags: list[str] = Field(default_factory=list)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_config(self) -> "ConnectorDefinition":
        for key in self.config:
            lowered = str(key).lower()
            if lowered.endswith("_env"):
                continue
            if any(hint in lowered for hint in _FORBIDDEN_SECRET_HINTS):
                raise ValueError(
                    f"连接器配置禁止直接存放机密字段 {key}；请使用环境变量名（如 {key}_env）"
                )
        if self.type == ConnectorType.VOLUME:
            volume = self.config.get("volume")
            path = self.config.get("path")
            if not isinstance(volume, str) or not volume.strip():
                raise ValueError("volume 连接器必须提供 config.volume")
            if not isinstance(path, str) or not path.strip():
                raise ValueError("volume 连接器必须提供 config.path")
        elif self.type == ConnectorType.FILE:
            path = self.config.get("path")
            if not isinstance(path, str) or not path.strip():
                raise ValueError("file 连接器必须提供 config.path")
        elif self.type == ConnectorType.HTTP:
            url = self.config.get("url")
            if not isinstance(url, str) or not re.match(r"^https?://", url):
                raise ValueError("http 连接器必须提供 http(s) 开头的 config.url")
            timeout = self.config.get("timeout_seconds", 10)
            if not isinstance(timeout, (int, float)) or timeout <= 0:
                raise ValueError("http 连接器 config.timeout_seconds 必须为正数")
            token_env = self.config.get("token_env")
            if token_env is not None and (
                not isinstance(token_env, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", token_env)
            ):
                raise ValueError("http 连接器 config.token_env 必须为大写环境变量名")
        return self


class ConnectorDocument(StrictModel):
    version: str = "1.0.0"
    connectors: list[ConnectorDefinition] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> "ConnectorDocument":
        seen: set[str] = set()
        for connector in self.connectors:
            if connector.connector_id in seen:
                raise ValueError(f"连接器 ID 重复: {connector.connector_id}")
            seen.add(connector.connector_id)
        return self


class Condition(StrictModel):
    field: str = Field(min_length=1)
    operator: Literal[
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains",
        "is_null",
        "not_null",
        "regex",
    ]
    value: Any = None

    @model_validator(mode="after")
    def _check_value(self) -> "Condition":
        if self.operator in {"is_null", "not_null"}:
            return self
        if self.operator in {"in", "not_in"} and not isinstance(self.value, list):
            raise ValueError(f"filter 条件 {self.operator} 的 value 必须为数组")
        if self.operator == "regex":
            if not isinstance(self.value, str):
                raise ValueError("filter regex 的 value 必须为字符串")
            try:
                re.compile(self.value)
            except re.error as exc:
                raise ValueError(f"filter regex 非法: {exc}") from exc
        if self.value is None:
            raise ValueError(f"filter 条件 {self.operator} 必须提供 value")
        return self


class SelectFields(StrictModel):
    op: Literal["select"] = "select"
    fields: list[str] = Field(min_length=1)


class RenameFields(StrictModel):
    op: Literal["rename"] = "rename"
    mapping: dict[str, str] = Field(min_length=1)

    @field_validator("mapping")
    @classmethod
    def _non_empty_targets(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for source, target in value.items():
            source_key = source.strip()
            target_key = target.strip()
            if not source_key or not target_key:
                raise ValueError("rename 映射字段名不可为空")
            cleaned[source_key] = target_key
        return cleaned


class CastFields(StrictModel):
    op: Literal["cast"] = "cast"
    fields: dict[str, Literal["str", "int", "float", "bool", "datetime"]] = Field(min_length=1)
    on_error: Literal["drop_row", "keep_null", "fail"] = "drop_row"


class FilterRows(StrictModel):
    op: Literal["filter"] = "filter"
    conditions: list[Condition] = Field(min_length=1)


class DeriveField(StrictModel):
    field: str = Field(min_length=1)
    function: Literal[
        "constant",
        "concat",
        "coalesce",
        "lower",
        "upper",
        "length",
        "abs",
        "multiply",
        "divide",
        "round",
        "map",
    ]
    args: list[Any] = Field(default_factory=list)
    default: Any = None

    @model_validator(mode="after")
    def _check_args(self) -> "DeriveField":
        function = self.function
        if function == "constant" and len(self.args) != 1:
            raise ValueError("derive.constant 需要 1 个参数")
        if function == "concat":
            if len(self.args) < 1:
                raise ValueError("derive.concat 至少需要 1 个参数（字段名或 {value: ...}）")
        if function in {"coalesce", "lower", "upper", "length", "abs", "round"}:
            if len(self.args) < 1:
                raise ValueError(f"derive.{function} 需要字段参数")
            if function == "round" and len(self.args) > 2:
                raise ValueError("derive.round 最多 2 个参数")
        if function in {"multiply", "divide"}:
            if len(self.args) != 2:
                raise ValueError(f"derive.{function} 需要字段与系数 2 个参数")
        if function == "map":
            if len(self.args) != 2 or not isinstance(self.args[1], dict):
                raise ValueError("derive.map 需要 [字段, 映射对象] 2 个参数")
        return self


class DeriveFields(StrictModel):
    op: Literal["derive"] = "derive"
    fields: list[DeriveField] = Field(min_length=1)


class DedupRows(StrictModel):
    op: Literal["dedup"] = "dedup"
    keys: list[str] = Field(min_length=1)
    keep: Literal["first", "last"] = "last"
    order_by: str | None = None
    descending: bool = False


class Measure(StrictModel):
    alias: str = Field(min_length=1)
    aggregation: Literal["sum", "count", "avg", "min", "max", "count_distinct"]
    field: str | None = None

    @model_validator(mode="after")
    def _check_field(self) -> "Measure":
        if self.aggregation != "count":
            if not self.field or not self.field.strip():
                raise ValueError(f"aggregation={self.aggregation} 必须提供 field")
        return self


class AggregateRows(StrictModel):
    op: Literal["aggregate"] = "aggregate"
    group_by: list[str] = Field(default_factory=list)
    measures: list[Measure] = Field(min_length=1)


class LimitRows(StrictModel):
    op: Literal["limit"] = "limit"
    limit: int = Field(gt=0)


class JoinRows(StrictModel):
    op: Literal["join"] = "join"
    right_layer: str = Field(min_length=1)
    left_on: list[str] = Field(min_length=1)
    right_on: list[str] = Field(min_length=1)
    how: Literal["inner", "left"] = "inner"
    right_columns: list[str] | None = None
    prefix: str = ""

    @field_validator("left_on", "right_on", mode="before")
    @classmethod
    def _coerce_keys(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [value]
        return value

    @model_validator(mode="after")
    def _check_keys(self) -> "JoinRows":
        if len(self.left_on) != len(self.right_on):
            raise ValueError("join.left_on 与 right_on 长度必须一致")
        if any(not item.strip() for item in self.left_on + self.right_on):
            raise ValueError("join 连接键字段名不可为空")
        return self


TransformStep = Annotated[
    Union[
        SelectFields,
        RenameFields,
        CastFields,
        FilterRows,
        DeriveFields,
        DedupRows,
        AggregateRows,
        LimitRows,
        JoinRows,
    ],
    Field(discriminator="op"),
]


class Expectation(StrictModel):
    expectation_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    type: ExpectationType
    column: str | None = None
    columns: list[str] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)
    severity: ExpectationSeverity = ExpectationSeverity.FAIL
    description: str = ""

    @model_validator(mode="after")
    def _check_expectation(self) -> "Expectation":
        kind = self.type
        params = self.params
        if kind == ExpectationType.NOT_NULL:
            if not self.column or not self.column.strip():
                raise ValueError("not_null expectation 必须提供 column")
            max_null = params.get("max_null_count", 0)
            if not isinstance(max_null, int) or max_null < 0:
                raise ValueError("not_null params.max_null_count 必须为非负整数")
        elif kind == ExpectationType.UNIQUE:
            if not self.columns:
                raise ValueError("unique expectation 必须提供 columns")
            max_dups = params.get("max_duplicates", 0)
            if not isinstance(max_dups, int) or max_dups < 0:
                raise ValueError("unique params.max_duplicates 必须为非负整数")
        elif kind == ExpectationType.RANGE:
            if not self.column:
                raise ValueError("range expectation 必须提供 column")
            minimum = params.get("min")
            maximum = params.get("max")
            if minimum is None and maximum is None:
                raise ValueError("range expectation 至少提供 min 或 max")
            if minimum is not None and maximum is not None and minimum > maximum:
                raise ValueError("range params.min 不得大于 max")
            violations = params.get("max_violations", 0)
            if not isinstance(violations, int) or violations < 0:
                raise ValueError("range params.max_violations 必须为非负整数")
        elif kind == ExpectationType.REGEX:
            if not self.column:
                raise ValueError("regex expectation 必须提供 column")
            pattern = params.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise ValueError("regex expectation 必须提供 params.pattern")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"regex params.pattern 非法: {exc}") from exc
            violations = params.get("max_violations", 0)
            if not isinstance(violations, int) or violations < 0:
                raise ValueError("regex params.max_violations 必须为非负整数")
        elif kind == ExpectationType.ACCEPTED_VALUES:
            if not self.column:
                raise ValueError("accepted_values expectation 必须提供 column")
            values = params.get("values")
            if not isinstance(values, list) or not values:
                raise ValueError("accepted_values expectation 必须提供非空 params.values")
            violations = params.get("max_violations", 0)
            if not isinstance(violations, int) or violations < 0:
                raise ValueError("accepted_values params.max_violations 必须为非负整数")
        elif kind == ExpectationType.ROW_COUNT:
            minimum = params.get("min")
            maximum = params.get("max")
            if minimum is None and maximum is None:
                raise ValueError("row_count expectation 至少提供 min 或 max")
            if minimum is not None and (not isinstance(minimum, int) or minimum < 0):
                raise ValueError("row_count params.min 必须为非负整数")
            if maximum is not None and (not isinstance(maximum, int) or maximum < 0):
                raise ValueError("row_count params.max 必须为非负整数")
            if minimum is not None and maximum is not None and minimum > maximum:
                raise ValueError("row_count params.min 不得大于 max")
        elif kind == ExpectationType.FRESHNESS:
            if not self.column:
                raise ValueError("freshness expectation 必须提供 column")
            max_age = params.get("max_age_minutes")
            if not isinstance(max_age, (int, float)) or max_age <= 0:
                raise ValueError("freshness expectation 必须提供正数 params.max_age_minutes")
        return self


class LayerDefinition(StrictModel):
    layer_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    layer: LayerType
    description: str = ""
    source_layer: str | None = None
    operations: list[TransformStep] = Field(default_factory=list)
    expectations: list[Expectation] = Field(default_factory=list)


class PipelineDefinition(StrictModel):
    pipeline_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    name: str = Field(min_length=1, max_length=256)
    description: str = ""
    enabled: bool = True
    version: int = Field(default=1, ge=1)
    source_connector: str = Field(min_length=1)
    schedule: ScheduleSpec | None = None
    depends_on: list[str] = Field(default_factory=list)
    layers: list[LayerDefinition] = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_structure(self) -> "PipelineDefinition":
        layer_ids: list[str] = []
        for index, layer in enumerate(self.layers):
            if layer.layer_id in layer_ids:
                raise ValueError(f"层 ID 重复: {layer.layer_id}")
            if index == 0:
                if layer.layer != LayerType.ODS:
                    raise ValueError("管线第一层必须为 ODS 层")
                if layer.source_layer is not None:
                    raise ValueError("ODS 层直接从连接器接入，不能指定 source_layer")
            else:
                if layer.source_layer is not None:
                    if layer.source_layer not in layer_ids:
                        raise ValueError(
                            f"层 {layer.layer_id} 的 source_layer 必须引用更早的层: {layer.source_layer}"
                        )
                elif layer.layer == LayerType.ODS:
                    raise ValueError("ODS 层只能出现在管线第一层")
            layer_ids.append(layer.layer_id)

        resolved = {
            layer.layer_id: (
                layer.source_layer
                if layer.source_layer is not None or index == 0
                else self.layers[index - 1].layer_id
            )
            for index, layer in enumerate(self.layers)
        }
        for layer in self.layers:
            for step in layer.operations:
                if isinstance(step, JoinRows) and step.right_layer not in layer_ids:
                    raise ValueError(f"join.right_layer 不存在: {step.right_layer}")
                if isinstance(step, JoinRows) and step.right_layer == layer.layer_id:
                    raise ValueError("join.right_layer 不能引用当前层自身")
        expectation_ids: set[str] = set()
        for layer in self.layers:
            for expectation in layer.expectations:
                if expectation.expectation_id in expectation_ids:
                    raise ValueError(f"expectation_id 重复: {expectation.expectation_id}")
                expectation_ids.add(expectation.expectation_id)

        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("depends_on 不允许重复")
        if any(not item.strip() for item in self.depends_on):
            raise ValueError("depends_on 不允许空值")
        if self.pipeline_id in self.depends_on:
            raise ValueError("管线不能依赖自身")
        _ = resolved
        return self


class PipelineDocument(StrictModel):
    version: str = "1.0.0"
    pipelines: list[PipelineDefinition] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_dag(self) -> "PipelineDocument":
        ids = [pipeline.pipeline_id for pipeline in self.pipelines]
        if len(set(ids)) != len(ids):
            raise ValueError("管线 ID 重复")
        known = set(ids)
        dependencies = {pipeline.pipeline_id: list(pipeline.depends_on) for pipeline in self.pipelines}
        for pipeline_id, deps in dependencies.items():
            for dep in deps:
                if dep not in known:
                    raise ValueError(f"管线 {pipeline_id} 依赖不存在的管线: {dep}")
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node: str) -> None:
            if node in visited:
                return
            if node in visiting:
                raise ValueError(f"管线依赖存在环: {node}")
            visiting.add(node)
            for dep in dependencies.get(node, []):
                visit(dep)
            visiting.remove(node)
            visited.add(node)

        for pipeline_id in ids:
            visit(pipeline_id)
        return self


class LayerResult(StrictModel):
    layer_id: str
    layer: LayerType
    source_layer: str | None = None
    input_rows: int = 0
    output_rows: int = 0
    operations: int = 0


class ExpectationResult(StrictModel):
    expectation_id: str
    layer_id: str
    type: ExpectationType
    column: str | None = None
    severity: ExpectationSeverity
    status: Literal["passed", "failed"]
    observed: dict[str, Any] = Field(default_factory=dict)
    message: str = ""


class PipelineRun(StrictModel):
    run_id: str = Field(default_factory=lambda: new_id("prun"))
    tenant: str = Field(min_length=1)
    pipeline_id: str
    pipeline_version: int = 1
    status: RunStatus = RunStatus.PENDING
    trigger: TriggerType = TriggerType.MANUAL
    logical_date: datetime | None = None
    idempotency_key: str | None = None
    triggered_by: str = "system"
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
    layers: list[LayerResult] = Field(default_factory=list)
    expectations: list[ExpectationResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    alert_ids: list[str] = Field(default_factory=list)
    tables: dict[str, int] = Field(default_factory=dict)
    summary: dict[str, Any] = Field(default_factory=dict)


class DagStep(StrictModel):
    pipeline_id: str
    status: RunStatus
    run_id: str | None = None
    blocked_by: list[str] = Field(default_factory=list)
    error: str | None = None


class DagRun(StrictModel):
    dag_run_id: str = Field(default_factory=lambda: new_id("dag"))
    tenant: str = Field(min_length=1)
    status: RunStatus = RunStatus.PENDING
    trigger: TriggerType = TriggerType.MANUAL
    logical_date: datetime | None = None
    triggered_by: str = "system"
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None
    requested: list[str] = Field(default_factory=list)
    steps: list[DagStep] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


class TableInfo(StrictModel):
    tenant: str
    pipeline_id: str
    layer_id: str
    layer: LayerType
    pipeline_version: int
    run_id: str
    row_count: int
    updated_at: datetime


class ScheduleState(StrictModel):
    tenant: str
    pipeline_id: str
    last_slot: datetime | None = None
    updated_at: datetime = Field(default_factory=utc_now)


class BundleManifest(StrictModel):
    schema_version: str = "1.0.0"
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    artifact_counts: dict[str, int] = Field(default_factory=dict)
    generator: str = "build-data-4-agent"


class PipelineBundleContent(StrictModel):
    connectors: dict[str, Any]
    pipelines: dict[str, Any]
    quality_rules: dict[str, Any] | None = None


class BundleDocument(StrictModel):
    bundle_id: str = Field(default_factory=lambda: new_id("bundle"))
    tenant: str = Field(min_length=1)
    label: str = ""
    version: str = "1.0.0"
    created_at: datetime = Field(default_factory=utc_now)
    created_by: str = "system"
    manifest: BundleManifest
    content: PipelineBundleContent
