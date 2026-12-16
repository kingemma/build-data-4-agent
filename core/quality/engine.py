"""质量引擎：字段剖析与五类规则评估（纯确定性实现，不依赖外部模型）。"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Literal

from core.errors import PlatformError
from core.models import UnifiedEvent
from core.quality.models import (
    CompletenessParams,
    ConsistencyParams,
    FieldProfile,
    FreshnessParams,
    QualityProfile,
    QualityRule,
    RuleType,
    TargetSelector,
    UniquenessParams,
    ValidityParams,
)

PROFILE_BINS = 10
TOP_VALUE_LIMIT = 50
OTHER_BUCKET = "__other__"
SPECIAL_FIELDS = {
    "$event_id",
    "$source_id",
    "$source_type",
    "$entity_type",
    "$entity_id",
    "$event_time",
    "$ingest_time",
    "$payload_schema",
    "$payload_ref",
}


def is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def flatten_payload(payload: Any, prefix: str = "") -> dict[str, Any]:
    """把 payload 展平为点路径字段；列表与标量按原值保留。"""
    if not isinstance(payload, dict):
        return {prefix or "$value": payload}
    flattened: dict[str, Any] = {}
    for key, value in payload.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            flattened.update(flatten_payload(value, name))
        else:
            flattened[name] = value
    return flattened


def field_value(event: UnifiedEvent, payload: dict[str, Any] | None, field: str) -> Any:
    if field == "$event_id":
        return event.event_id
    if field == "$source_id":
        return event.source_id
    if field == "$source_type":
        return event.source_type.value
    if field == "$entity_type":
        return event.entity_ref.type
    if field == "$entity_id":
        return event.entity_ref.id
    if field == "$event_time":
        return event.event_time.isoformat()
    if field == "$ingest_time":
        return event.ingest_time.isoformat()
    if field == "$payload_schema":
        return event.payload_schema
    if field == "$payload_ref":
        return event.payload_ref
    current: Any = payload
    for part in field.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def resolve_reference_time(as_of: datetime | None) -> datetime:
    if as_of is None:
        return datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        return as_of.replace(tzinfo=timezone.utc)
    return as_of.astimezone(timezone.utc)


def validate_target(target: TargetSelector) -> None:
    if target.asset_ref and not target.source_id and not target.entity_type:
        raise PlatformError(
            "target.asset_ref 需配合 source_id 或 entity_type 才能选择事件",
            code="INVALID_TARGET",
        )


def target_key(target: TargetSelector) -> str:
    return (
        f"{target.tenant or ''}|{target.source_id or ''}|"
        f"{target.entity_type or ''}|{target.asset_ref or ''}"
    )


def filter_entries(
    entries: list[tuple[UnifiedEvent, dict[str, Any] | None]],
    target: TargetSelector,
) -> list[tuple[UnifiedEvent, dict[str, Any] | None]]:
    return [
        (event, payload)
        for event, payload in entries
        if target.matches_event(
            source_id=event.source_id, entity_type=event.entity_ref.type
        )
    ]


# ---- 字段剖析 ----


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except TypeError:
        return str(value)


def _build_field_profile(field: str, values: list[Any]) -> FieldProfile:
    count = len(values)
    present = [value for value in values if not is_missing(value)]
    null_count = count - len(present)
    distinct_count = len({_canonical(value) for value in present})
    if not present:
        return FieldProfile(
            field=field,
            kind="empty",
            count=count,
            null_count=null_count,
            distinct_count=0,
        )
    if all(isinstance(value, bool) for value in present):
        kind: Literal["numeric", "boolean", "string", "empty"] = "boolean"
    elif all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(float(value))
        for value in present
    ):
        kind = "numeric"
    else:
        kind = "string"

    if kind == "numeric":
        numbers = [float(value) for value in present]
        minimum = min(numbers)
        maximum = max(numbers)
        mean = sum(numbers) / len(numbers)
        if maximum > minimum:
            width = (maximum - minimum) / PROFILE_BINS
            bins = [
                {
                    "lower": minimum + index * width,
                    "upper": minimum + (index + 1) * width,
                    "count": 0.0,
                }
                for index in range(PROFILE_BINS)
            ]
            for number in numbers:
                index = min(int((number - minimum) / width), PROFILE_BINS - 1)
                bins[index]["count"] += 1.0
        else:
            bins = [{"lower": minimum, "upper": minimum + 1.0, "count": float(len(numbers))}]
        return FieldProfile(
            field=field,
            kind="numeric",
            count=count,
            null_count=null_count,
            distinct_count=distinct_count,
            min=minimum,
            max=maximum,
            mean=mean,
            bins=bins,
        )

    counts = Counter(
        ("true" if value else "false") if isinstance(value, bool) else str(value)
        for value in present
    )
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    truncated = len(ordered) > TOP_VALUE_LIMIT
    if truncated:
        kept = dict(ordered[:TOP_VALUE_LIMIT])
        remainder = sum(value for _, value in ordered[TOP_VALUE_LIMIT:])
        kept[OTHER_BUCKET] = remainder
        value_counts = kept
    else:
        value_counts = dict(ordered)
    return FieldProfile(
        field=field,
        kind=kind,
        count=count,
        null_count=null_count,
        distinct_count=distinct_count,
        value_counts=value_counts,
        truncated=truncated,
    )


def build_profile(
    *,
    tenant: str,
    target: TargetSelector,
    entries: list[tuple[UnifiedEvent, dict[str, Any] | None]],
    as_of: datetime,
    captured_at: datetime | None = None,
) -> QualityProfile:
    filtered = filter_entries(entries, target)
    flattened = [
        flatten_payload(payload) if isinstance(payload, dict) else {}
        for _, payload in filtered
    ]
    all_fields: set[str] = set()
    for item in flattened:
        all_fields.update(item)
    fields: dict[str, FieldProfile] = {}
    for field in sorted(all_fields):
        values = [item.get(field) for item in flattened]
        fields[field] = _build_field_profile(field, values)
    return QualityProfile(
        tenant=tenant,
        target=target,
        as_of=resolve_reference_time(as_of),
        captured_at=captured_at or datetime.now(timezone.utc),
        event_count=len(filtered),
        fields=fields,
    )


# ---- 五类规则评估 ----


def _comparable_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


def _equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    left_number = _comparable_number(left)
    right_number = _comparable_number(right)
    if left_number is not None and right_number is not None:
        return math.isclose(left_number, right_number, rel_tol=1e-9, abs_tol=1e-9)
    return left == right


def evaluate_rule(
    rule: QualityRule,
    entries: list[tuple[UnifiedEvent, dict[str, Any] | None]],
    *,
    as_of: datetime,
) -> dict[str, Any]:
    """返回 status/score/violating_event_ids/metrics/message 的字典。"""
    filtered = filter_entries(entries, rule.target)
    event_count = len(filtered)
    if event_count == 0:
        return {
            "status": "skipped",
            "score": None,
            "event_count": 0,
            "violating_event_ids": [],
            "metrics": {"event_count": 0},
            "message": "目标范围内无事件，跳过评估",
        }
    if rule.type == RuleType.COMPLETENESS:
        params = CompletenessParams.model_validate(rule.params)
        missing_ids: list[str] = []
        for event, payload in filtered:
            if is_missing(field_value(event, payload, params.field)):
                missing_ids.append(event.event_id)
        present = event_count - len(missing_ids)
        ratio = present / event_count
        passed = ratio >= params.min_ratio - 1e-12
        return {
            "status": "passed" if passed else "failed",
            "score": ratio,
            "event_count": event_count,
            "violating_event_ids": missing_ids if not passed else [],
            "metrics": {
                "field": params.field,
                "present": present,
                "total": event_count,
                "ratio": round(ratio, 6),
                "min_ratio": params.min_ratio,
            },
            "message": (
                f"字段 {params.field} 完整率 {ratio:.3f} >= {params.min_ratio}"
                if passed
                else f"字段 {params.field} 完整率 {ratio:.3f} < {params.min_ratio}，缺失 {len(missing_ids)} 条"
            ),
        }

    if rule.type == RuleType.FRESHNESS:
        params = FreshnessParams.model_validate(rule.params)
        reference = resolve_reference_time(as_of)
        latest = max(event.event_time for event, _ in filtered)
        age_minutes = max((reference - latest).total_seconds() / 60.0, 0.0)
        passed = age_minutes <= params.max_age_minutes + 1e-9
        return {
            "status": "passed" if passed else "failed",
            "score": 1.0 if passed else 0.0,
            "event_count": event_count,
            "violating_event_ids": (
                [] if passed else [event.event_id for event, _ in filtered]
            ),
            "metrics": {
                "latest_event_time": latest.isoformat(),
                "age_minutes": round(age_minutes, 3),
                "max_age_minutes": params.max_age_minutes,
                "reference_time": reference.isoformat(),
            },
            "message": (
                f"最新事件延迟 {age_minutes:.1f} 分钟 <= {params.max_age_minutes}"
                if passed
                else f"最新事件延迟 {age_minutes:.1f} 分钟 > {params.max_age_minutes}，数据不新鲜"
            ),
        }

    if rule.type == RuleType.UNIQUENESS:
        params = UniquenessParams.model_validate(rule.params)
        keys: list[tuple[list[str], tuple[str, ...]]] = []
        for event, payload in filtered:
            values = [field_value(event, payload, field) for field in params.fields]
            if any(is_missing(value) for value in values):
                continue
            keys.append(([event.event_id], tuple(_canonical(value) for value in values)))
        if not keys:
            return {
                "status": "passed",
                "score": 1.0,
                "event_count": event_count,
                "violating_event_ids": [],
                "metrics": {
                    "fields": params.fields,
                    "checked": 0,
                    "unique": 0,
                    "duplicate_ratio": 0.0,
                    "max_duplicate_ratio": params.max_duplicate_ratio,
                },
                "message": "没有可比较的非空键，唯一性视为通过",
            }
        counter = Counter(key for _, key in keys)
        unique = len(counter)
        checked = len(keys)
        duplicate_ratio = 1.0 - unique / checked
        passed = duplicate_ratio <= params.max_duplicate_ratio + 1e-12
        violating = (
            [
                event_id
                for event_ids, key in keys
                if counter[key] > 1
                for event_id in event_ids
            ]
            if not passed
            else []
        )
        duplicate_examples = [
            "/".join(key) for key, count in counter.most_common(5) if count > 1
        ]
        return {
            "status": "passed" if passed else "failed",
            "score": unique / checked,
            "event_count": event_count,
            "violating_event_ids": list(dict.fromkeys(violating)),
            "metrics": {
                "fields": params.fields,
                "checked": checked,
                "unique": unique,
                "duplicate_ratio": round(duplicate_ratio, 6),
                "max_duplicate_ratio": params.max_duplicate_ratio,
                "duplicate_examples": duplicate_examples,
            },
            "message": (
                f"字段 {params.fields} 重复率 {duplicate_ratio:.3f} <= {params.max_duplicate_ratio}"
                if passed
                else f"字段 {params.fields} 重复率 {duplicate_ratio:.3f} > {params.max_duplicate_ratio}，重复键 {duplicate_examples}"
            ),
        }

    if rule.type == RuleType.VALIDITY:
        params = ValidityParams.model_validate(rule.params)
        regex = re.compile(params.pattern) if params.pattern else None
        checked = 0
        invalid_ids: list[str] = []

        def valid_value(value: Any) -> bool:
            if params.allowed_values is not None and not any(
                _equal(value, allowed) for allowed in params.allowed_values
            ):
                return False
            if params.min_value is not None or params.max_value is not None:
                number = _comparable_number(value)
                if number is None:
                    return False
                if params.min_value is not None and number < params.min_value:
                    return False
                if params.max_value is not None and number > params.max_value:
                    return False
            if regex is not None:
                if not isinstance(value, str) or regex.search(value) is None:
                    return False
            return True

        for event, payload in filtered:
            value = field_value(event, payload, params.field)
            if is_missing(value):
                continue
            checked += 1
            if not valid_value(value):
                invalid_ids.append(event.event_id)
        valid_count = checked - len(invalid_ids)
        valid_ratio = valid_count / checked if checked else 1.0
        passed = (1.0 - valid_ratio) <= params.max_invalid_ratio + 1e-12
        return {
            "status": "passed" if passed else "failed",
            "score": valid_ratio,
            "event_count": event_count,
            "violating_event_ids": invalid_ids if not passed else [],
            "metrics": {
                "field": params.field,
                "checked": checked,
                "valid": valid_count,
                "invalid": len(invalid_ids),
                "valid_ratio": round(valid_ratio, 6),
                "max_invalid_ratio": params.max_invalid_ratio,
            },
            "message": (
                f"字段 {params.field} 有效率 {valid_ratio:.3f}，非法 {len(invalid_ids)} 条"
                if passed
                else f"字段 {params.field} 非法值 {len(invalid_ids)} 条，超过容忍上限 {params.max_invalid_ratio}"
            ),
        }

    # consistency
    params = ConsistencyParams.model_validate(rule.params)
    checked = 0
    invalid_ids = []
    for event, payload in filtered:
        if params.when_field is not None:
            when_value = field_value(event, payload, params.when_field)
            if is_missing(when_value) or not _equal(when_value, params.when_value):
                continue
        left = field_value(event, payload, params.left_field)
        right = (
            field_value(event, payload, params.right_field)
            if params.right_field is not None
            else params.right_value
        )
        if is_missing(left) or is_missing(right):
            continue
        checked += 1
        if params.operator in {"eq", "neq"}:
            equal = _equal(left, right)
            valid = equal if params.operator == "eq" else not equal
        else:
            left_number = _comparable_number(left)
            right_number = _comparable_number(right)
            if left_number is None or right_number is None:
                valid = False
            elif params.operator == "gt":
                valid = left_number > right_number
            elif params.operator == "gte":
                valid = left_number >= right_number
            elif params.operator == "lt":
                valid = left_number < right_number
            else:
                valid = left_number <= right_number
        if not valid:
            invalid_ids.append(event.event_id)
    valid_count = checked - len(invalid_ids)
    valid_ratio = valid_count / checked if checked else 1.0
    passed = (1.0 - valid_ratio) <= params.max_invalid_ratio + 1e-12
    return {
        "status": "passed" if passed else "failed",
        "score": valid_ratio,
        "event_count": event_count,
        "violating_event_ids": invalid_ids if not passed else [],
        "metrics": {
            "left_field": params.left_field,
            "operator": params.operator,
            "right_field": params.right_field,
            "right_value": params.right_value,
            "checked": checked,
            "valid": valid_count,
            "invalid": len(invalid_ids),
            "valid_ratio": round(valid_ratio, 6),
            "max_invalid_ratio": params.max_invalid_ratio,
        },
        "message": (
            f"一致性校验通过（checked={checked}）"
            if passed
            else f"一致性校验失败：{len(invalid_ids)} 条不满足 {params.left_field} {params.operator} "
            f"{params.right_field if params.right_field is not None else params.right_value}"
        ),
    }
