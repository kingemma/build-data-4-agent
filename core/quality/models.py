"""数据质量与治理模型：规则、剖析、漂移、告警、阻断、质量 fact 与治理 Agent 记录。"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from core.models import Fact, StrictModel, new_ulid


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}-{new_ulid()}"


class RuleType(StrEnum):
    COMPLETENESS = "completeness"
    FRESHNESS = "freshness"
    UNIQUENESS = "uniqueness"
    VALIDITY = "validity"
    CONSISTENCY = "consistency"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class RuleSource(StrEnum):
    MANUAL = "manual"
    AGENT = "agent"


class DriftMethod(StrEnum):
    KS = "ks"
    PSI = "psi"
    WASSERSTEIN = "wasserstein"
    CHI_SQUARE = "chi_square"
    JS = "js"


class AlertKind(StrEnum):
    RULE_VIOLATION = "rule_violation"
    DRIFT = "drift"
    EXPECTATION = "expectation"


class AlertStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class SuggestionKind(StrEnum):
    PII_DETECTION = "pii_detection"
    RULE_RECOMMENDATION = "rule_recommendation"
    METADATA_COMPLETION = "metadata_completion"


class SuggestionStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class TargetSelector(StrictModel):
    """目标选择器：tenant/source_id/entity_type/asset_ref 均可选，留空表示租户内全部。"""

    tenant: str | None = None
    source_id: str | None = None
    entity_type: str | None = None
    asset_ref: str | None = None

    @field_validator("tenant", "source_id", "entity_type", "asset_ref", mode="before")
    @classmethod
    def _normalize_empty(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @property
    def label(self) -> str:
        parts = []
        if self.source_id:
            parts.append(f"source={self.source_id}")
        if self.entity_type:
            parts.append(f"entity={self.entity_type}")
        if self.asset_ref:
            parts.append(f"asset={self.asset_ref}")
        return "/".join(parts) if parts else "*"

    def matches_event(self, *, source_id: str, entity_type: str) -> bool:
        if self.source_id and self.source_id != source_id:
            return False
        if self.entity_type and self.entity_type != entity_type:
            return False
        return True


def _validate_rule_params(rule_type: RuleType, params: dict[str, Any]) -> dict[str, Any]:
    model = PARAM_MODELS[rule_type]
    validated = model.model_validate(params)
    return validated.model_dump(mode="json")


class CompletenessParams(StrictModel):
    field: str = Field(min_length=1)
    min_ratio: float = Field(default=1.0, ge=0.0, le=1.0)


class FreshnessParams(StrictModel):
    max_age_minutes: float = Field(gt=0)


class UniquenessParams(StrictModel):
    fields: list[str] = Field(min_length=1)
    max_duplicate_ratio: float = Field(default=0.0, ge=0.0, le=1.0)

    @field_validator("fields")
    @classmethod
    def _non_empty_fields(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("uniqueness.fields 不允许空字段名")
        return cleaned


class ValidityParams(StrictModel):
    field: str = Field(min_length=1)
    allowed_values: list[Any] | None = None
    min_value: float | None = None
    max_value: float | None = None
    pattern: str | None = None
    max_invalid_ratio: float = Field(default=0.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_constraints(self) -> "ValidityParams":
        if (
            self.allowed_values is None
            and self.min_value is None
            and self.max_value is None
            and self.pattern is None
        ):
            raise ValueError("validity 规则至少需要一个约束（allowed_values/min_value/max_value/pattern）")
        if self.allowed_values is not None and len(self.allowed_values) == 0:
            raise ValueError("validity.allowed_values 不能为空数组")
        if (
            self.min_value is not None
            and self.max_value is not None
            and self.min_value > self.max_value
        ):
            raise ValueError("validity.min_value 不得大于 max_value")
        if self.pattern is not None:
            import re

            try:
                re.compile(self.pattern)
            except re.error as exc:
                raise ValueError(f"validity.pattern 非法正则: {exc}") from exc
        return self


class ConsistencyParams(StrictModel):
    left_field: str = Field(min_length=1)
    operator: Literal["eq", "neq", "gt", "gte", "lt", "lte"]
    right_field: str | None = None
    right_value: Any = None
    when_field: str | None = None
    when_value: Any = None
    max_invalid_ratio: float = Field(default=0.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_sides(self) -> "ConsistencyParams":
        if self.right_field is None and self.right_value is None:
            raise ValueError("consistency 规则必须提供 right_field 或 right_value")
        if self.right_field is not None and self.right_value is not None:
            raise ValueError("consistency 规则 right_field 与 right_value 只能二选一")
        if (self.when_field is None) != (self.when_value is None):
            raise ValueError("consistency when_field 与 when_value 必须同时提供")
        return self


PARAM_MODELS: dict[RuleType, type[StrictModel]] = {
    RuleType.COMPLETENESS: CompletenessParams,
    RuleType.FRESHNESS: FreshnessParams,
    RuleType.UNIQUENESS: UniquenessParams,
    RuleType.VALIDITY: ValidityParams,
    RuleType.CONSISTENCY: ConsistencyParams,
}


class QualityRule(StrictModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    rule_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    name: str = Field(min_length=1, max_length=256)
    description: str = ""
    type: RuleType
    severity: Severity = Severity.WARNING
    blocking: bool = False
    enabled: bool = True
    target: TargetSelector = Field(default_factory=TargetSelector)
    params: dict[str, Any]
    version: int = Field(default=1, ge=1)
    source: RuleSource = RuleSource.MANUAL
    source_suggestion_id: str | None = None
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_params(self) -> "QualityRule":
        normalized = _validate_rule_params(self.type, self.params)
        if normalized != self.params:
            self.params = normalized
        return self

    @property
    def primary_field(self) -> str | None:
        if self.type == RuleType.COMPLETENESS:
            return str(self.params.get("field") or "") or None
        if self.type == RuleType.UNIQUENESS:
            fields = self.params.get("fields") or []
            return str(fields[0]) if fields else None
        if self.type == RuleType.VALIDITY:
            return str(self.params.get("field") or "") or None
        if self.type == RuleType.CONSISTENCY:
            return str(self.params.get("left_field") or "") or None
        return None

    def typed_params(self) -> Any:
        return PARAM_MODELS[self.type].model_validate(self.params)


class DriftSettings(StrictModel):
    default_methods: list[DriftMethod] = Field(
        default_factory=lambda: [
            DriftMethod.KS,
            DriftMethod.PSI,
            DriftMethod.WASSERSTEIN,
            DriftMethod.CHI_SQUARE,
            DriftMethod.JS,
        ]
    )
    ks: float = Field(default=0.2, ge=0.0)
    psi: float = Field(default=0.2, ge=0.0)
    wasserstein: float = Field(default=0.1, ge=0.0)
    chi_square_p: float = Field(default=0.05, ge=0.0, le=1.0)
    js: float = Field(default=0.1, ge=0.0)
    severity: Severity = Severity.WARNING
    auto_alert: bool = True

    @field_validator("default_methods")
    @classmethod
    def _non_empty_methods(cls, value: list[DriftMethod]) -> list[DriftMethod]:
        if not value:
            raise ValueError("drift.default_methods 不能为空")
        return list(dict.fromkeys(value))

    def threshold_for(self, method: DriftMethod) -> float:
        field = "chi_square_p" if method == DriftMethod.CHI_SQUARE else method.value
        return float(getattr(self, field))


class QualityRuleDocument(StrictModel):
    version: str = "1.0.0"
    fact_validity_minutes: float = Field(default=1440.0, gt=0.0)
    drift: DriftSettings = Field(default_factory=DriftSettings)
    rules: list[QualityRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> "QualityRuleDocument":
        seen: set[str] = set()
        for rule in self.rules:
            if rule.rule_id in seen:
                raise ValueError(f"规则 ID 重复: {rule.rule_id}")
            seen.add(rule.rule_id)
        return self


class FieldProfile(StrictModel):
    field: str
    kind: Literal["numeric", "boolean", "string", "empty"]
    count: int = Field(ge=0)
    null_count: int = Field(ge=0)
    distinct_count: int = Field(ge=0)
    min: float | None = None
    max: float | None = None
    mean: float | None = None
    bins: list[dict[str, float]] = Field(default_factory=list)
    value_counts: dict[str, int] = Field(default_factory=dict)
    truncated: bool = False

    @property
    def non_null_count(self) -> int:
        return self.count - self.null_count

    @property
    def null_ratio(self) -> float:
        return self.null_count / self.count if self.count else 0.0


class QualityProfile(StrictModel):
    profile_id: str = Field(default_factory=lambda: new_id("profile"))
    tenant: str = Field(min_length=1)
    target: TargetSelector
    as_of: datetime
    captured_at: datetime = Field(default_factory=utc_now)
    event_count: int = Field(ge=0)
    fields: dict[str, FieldProfile] = Field(default_factory=dict)


class DriftResult(StrictModel):
    drift_id: str = Field(default_factory=lambda: new_id("drift"))
    tenant: str = Field(min_length=1)
    baseline_profile_id: str
    current_profile_id: str
    field: str
    method: DriftMethod
    statistic: float = Field(ge=0.0)
    threshold: float
    drifted: bool
    p_value: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class QualityAlert(StrictModel):
    alert_id: str = Field(default_factory=lambda: new_id("qalert"))
    tenant: str = Field(min_length=1)
    kind: AlertKind
    rule_id: str | None = None
    run_id: str | None = None
    drift_id: str | None = None
    field: str | None = None
    severity: Severity = Severity.WARNING
    status: AlertStatus = AlertStatus.OPEN
    message: str
    metrics: dict[str, Any] = Field(default_factory=dict)
    block_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    acknowledged_by: str | None = None
    acknowledged_at: datetime | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    resolution_note: str = ""


class QualityBlock(StrictModel):
    block_id: str = Field(default_factory=lambda: new_id("qblock"))
    tenant: str = Field(min_length=1)
    rule_id: str | None = None
    run_id: str | None = None
    alert_id: str | None = None
    target: TargetSelector
    event_ids: list[str] = Field(default_factory=list)
    reason: str
    created_at: datetime = Field(default_factory=utc_now)
    released_at: datetime | None = None
    released_by: str | None = None
    active: bool = True

    def matches(
        self,
        *,
        tenant: str,
        event_id: str,
        source_id: str,
        entity_type: str,
    ) -> bool:
        if not self.active or self.tenant != tenant:
            return False
        if self.target.tenant and self.target.tenant != tenant:
            return False
        if self.event_ids:
            return event_id in self.event_ids
        if self.target.source_id and self.target.source_id != source_id:
            return False
        if self.target.entity_type and self.target.entity_type != entity_type:
            return False
        return True


class QualityFact(StrictModel):
    tenant: str = Field(min_length=1)
    fact: Fact
    rule_id: str | None = None
    run_id: str | None = None
    target: TargetSelector
    status: Literal["passed", "failed"]
    metrics: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class RuleResult(StrictModel):
    rule_id: str
    rule_type: RuleType
    target: TargetSelector
    field: str | None = None
    status: Literal["passed", "failed", "skipped"]
    score: float | None = None
    event_count: int = 0
    violating_event_ids: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    alert_id: str | None = None
    fact_id: str | None = None
    block_id: str | None = None
    message: str = ""


class QualityRun(StrictModel):
    run_id: str = Field(default_factory=lambda: new_id("run"))
    tenant: str = Field(min_length=1)
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime = Field(default_factory=utc_now)
    as_of: datetime
    triggered_by: str = "system"
    rule_ids: list[str] = Field(default_factory=list)
    profile_ids: list[str] = Field(default_factory=list)
    results: list[RuleResult] = Field(default_factory=list)
    alert_ids: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)
    block_ids: list[str] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)
    status: str = "completed"


class PIIDetection(StrictModel):
    field: str
    category: str
    confidence: float = Field(ge=0.0, le=1.0)
    sample_count: int = Field(ge=0)
    suggested_tag: str = "pii"


class AgentSuggestion(StrictModel):
    suggestion_id: str = Field(default_factory=lambda: new_id("sug"))
    tenant: str = Field(min_length=1)
    kind: SuggestionKind
    title: str
    description: str = ""
    target: TargetSelector
    payload: dict[str, Any] = Field(default_factory=dict)
    status: SuggestionStatus = SuggestionStatus.PENDING
    created_by: str = "governance-agent"
    source_run_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    decided_at: datetime | None = None
    decided_by: str | None = None
    decision_note: str = ""


class AgentRun(StrictModel):
    run_id: str = Field(default_factory=lambda: new_id("agent"))
    tenant: str = Field(min_length=1)
    kind: Literal["analyze", "diagnose"]
    actor: str
    request: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class AgentAnalysis(StrictModel):
    run_id: str
    tenant: str
    target: TargetSelector
    analyzed_events: int
    analyzed_assets: int
    pii_detections: list[PIIDetection] = Field(default_factory=list)
    rule_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    metadata_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    suggestion_ids: list[str] = Field(default_factory=list)


class RootCauseDiagnosis(StrictModel):
    run_id: str
    tenant: str
    alert_id: str | None = None
    run_id_ref: str | None = None
    target: TargetSelector = Field(default_factory=TargetSelector)
    root_cause: str
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    remediation: list[str] = Field(default_factory=list)
    related_alerts: list[str] = Field(default_factory=list)
    related_drifts: list[dict[str, Any]] = Field(default_factory=list)
