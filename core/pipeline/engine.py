"""声明式管线执行引擎：纯函数变换步骤与 expectations 评估（确定性、无外部引擎依赖）。"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from core.errors import ContractViolationError
from core.pipeline.models import (
    AggregateRows,
    CastFields,
    Condition,
    DedupRows,
    DeriveField,
    DeriveFields,
    Expectation,
    ExpectationResult,
    ExpectationSeverity,
    ExpectationType,
    FilterRows,
    JoinRows,
    LayerDefinition,
    LayerResult,
    LayerType,
    LimitRows,
    PipelineDefinition,
    RenameFields,
    SelectFields,
)


@dataclass
class LayerOutcome:
    layer_id: str
    layer: LayerType
    source_layer: str | None
    input_rows: int
    output_rows: int
    operations: int
    rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PipelineOutcome:
    layers: list[LayerOutcome]
    expectations: list[ExpectationResult]
    layer_results: list[LayerResult]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _to_number(value: Any) -> float | None:
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        try:
            stripped = value.strip()
            if stripped == "":
                return None
            return float(stripped)
        except ValueError:
            return None
    return None


def _parse_value(value: Any, target: str) -> Any:
    if value is None:
        return None
    if target == "str":
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)
    if target == "int":
        if isinstance(value, bool):
            raise ValueError("布尔值不能转换为 int")
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if math.isnan(value) or math.isinf(value):
                raise ValueError("非法浮点数")
            return int(value)
        return int(str(value).strip())
    if target == "float":
        if isinstance(value, bool):
            raise ValueError("布尔值不能转换为 float")
        number = float(str(value).strip()) if isinstance(value, str) else float(value)
        if math.isnan(number) or math.isinf(number):
            raise ValueError("非法浮点数")
        return number
    if target == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        lowered = str(value).strip().lower()
        if lowered in {"true", "1", "yes", "y"}:
            return True
        if lowered in {"false", "0", "no", "n"}:
            return False
        raise ValueError(f"无法转换为 bool: {value}")
    if target == "datetime":
        if isinstance(value, datetime):
            return value.isoformat()
        text = str(value).strip()
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.isoformat()
    raise ValueError(f"未知类型: {target}")


def _matches_condition(row: dict[str, Any], condition: Condition) -> bool:
    value = row.get(condition.field)
    operator = condition.operator
    expected = condition.value
    if operator == "is_null":
        return value is None
    if operator == "not_null":
        return value is not None
    if operator == "eq":
        return value == expected
    if operator == "ne":
        return value != expected
    if operator in {"gt", "gte", "lt", "lte"}:
        left = _to_number(value)
        right = _to_number(expected)
        if left is None or right is None:
            return False
        if operator == "gt":
            return left > right
        if operator == "gte":
            return left >= right
        if operator == "lt":
            return left < right
        return left <= right
    if operator == "in":
        return value in expected
    if operator == "not_in":
        return value not in expected
    if operator == "contains":
        if isinstance(value, (list, tuple, set)):
            return expected in value
        if value is None:
            return False
        return str(expected) in str(value)
    if operator == "regex":
        return isinstance(value, str) and re.search(expected, value) is not None
    return False


def _apply_derive(row: dict[str, Any], spec: DeriveField) -> Any:
    function = spec.function
    args = spec.args
    if function == "constant":
        return args[0]
    if function == "concat":
        parts: list[str] = []
        for arg in args:
            if isinstance(arg, dict) and "value" in arg:
                value = arg["value"]
            else:
                value = row.get(str(arg))
            if value is not None:
                parts.append(str(value))
        return "".join(parts) if parts else spec.default
    if function == "coalesce":
        for arg in args:
            value = row.get(str(arg))
            if value is not None and value != "":
                return value
        return spec.default
    if function in {"lower", "upper", "length", "abs", "round"}:
        value = row.get(str(args[0]))
        if value is None:
            return spec.default
        if function == "lower":
            return str(value).lower()
        if function == "upper":
            return str(value).upper()
        if function == "length":
            return len(str(value))
        number = _to_number(value)
        if number is None:
            raise ContractViolationError(f"derive.{function} 需要数值字段 {args[0]}")
        if function == "abs":
            return abs(number)
        digits = int(args[1]) if len(args) > 1 else 0
        return round(number, digits)
    if function in {"multiply", "divide"}:
        value = _to_number(row.get(str(args[0])))
        factor = _to_number(args[1])
        if value is None or factor is None:
            return spec.default
        if function == "multiply":
            return value * factor
        if factor == 0:
            raise ContractViolationError("derive.divide 系数不能为 0")
        return value / factor
    if function == "map":
        value = row.get(str(args[0]))
        mapping = args[1]
        if not isinstance(mapping, dict):
            raise ContractViolationError("derive.map 映射必须为对象")
        if value in mapping:
            return mapping[value]
        if str(value) in mapping:
            return mapping[str(value)]
        return spec.default
    raise ContractViolationError(f"未知 derive 函数: {function}")


def _apply_step(
    rows: list[dict[str, Any]],
    step: Any,
    computed_layers: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    if isinstance(step, SelectFields):
        fields = list(step.fields)
        return [{name: row.get(name) for name in fields} for row in rows]
    if isinstance(step, RenameFields):
        result: list[dict[str, Any]] = []
        for row in rows:
            renamed: dict[str, Any] = {}
            for key, value in row.items():
                renamed[step.mapping.get(key, key)] = value
            result.append(renamed)
        return result
    if isinstance(step, CastFields):
        result = []
        for row in rows:
            updated = dict(row)
            failed = False
            for field_name, target in step.fields.items():
                if field_name not in updated:
                    continue
                try:
                    updated[field_name] = _parse_value(updated[field_name], target)
                except (ValueError, TypeError) as exc:
                    if step.on_error == "fail":
                        raise ContractViolationError(
                            f"cast 字段 {field_name} 为 {target} 失败: {exc}"
                        ) from exc
                    if step.on_error == "drop_row":
                        failed = True
                        break
                    updated[field_name] = None
            if failed:
                continue
            result.append(updated)
        return result
    if isinstance(step, FilterRows):
        return [
            row for row in rows
            if all(_matches_condition(row, condition) for condition in step.conditions)
        ]
    if isinstance(step, DeriveFields):
        result = []
        for row in rows:
            updated = dict(row)
            for spec in step.fields:
                updated[spec.field] = _apply_derive(updated, spec)
            result.append(updated)
        return result
    if isinstance(step, DedupRows):
        working = list(rows)
        if step.order_by:
            working.sort(
                key=lambda item: (item.get(step.order_by) is None, item.get(step.order_by)),
                reverse=step.descending,
            )
        deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in working:
            key = tuple(
                json.dumps(row.get(field_name), ensure_ascii=False, sort_keys=True)
                for field_name in step.keys
            )
            if step.keep == "first":
                deduped.setdefault(key, row)
            else:
                deduped[key] = row
        return list(deduped.values())
    if isinstance(step, AggregateRows):
        groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for row in rows:
            key = tuple(
                json.dumps(row.get(field_name), ensure_ascii=False, sort_keys=True)
                for field_name in step.group_by
            )
            groups.setdefault(key, []).append(row)
        if not step.group_by and not groups:
            groups[()] = []
        result = []
        for key in sorted(groups):
            members = groups[key]
            sample = members[0] if members else {}
            output: dict[str, Any] = {
                field_name: sample.get(field_name) for field_name in step.group_by
            }
            for measure in step.measures:
                if measure.aggregation == "count":
                    if measure.field:
                        output[measure.alias] = sum(
                            1 for row in members if row.get(measure.field) is not None
                        )
                    else:
                        output[measure.alias] = len(members)
                    continue
                values = [
                    row.get(measure.field)
                    for row in members
                    if row.get(measure.field) is not None
                ]
                if measure.aggregation == "count_distinct":
                    output[measure.alias] = len(
                        {
                            json.dumps(value, ensure_ascii=False, sort_keys=True)
                            for value in values
                        }
                    )
                    continue
                numbers = [
                    number
                    for number in (_to_number(value) for value in values)
                    if number is not None
                ]
                if measure.aggregation == "sum":
                    output[measure.alias] = sum(numbers)
                elif measure.aggregation == "avg":
                    output[measure.alias] = (
                        sum(numbers) / len(numbers) if numbers else None
                    )
                elif measure.aggregation == "min":
                    output[measure.alias] = min(numbers) if numbers else None
                elif measure.aggregation == "max":
                    output[measure.alias] = max(numbers) if numbers else None
            result.append(output)
        return result
    if isinstance(step, LimitRows):
        return list(rows[: step.limit])
    if isinstance(step, JoinRows):
        if step.right_layer not in computed_layers:
            raise ContractViolationError(
                f"join.right_layer 尚未计算或不存在: {step.right_layer}"
            )
        right_rows = computed_layers[step.right_layer]
        index: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for right in right_rows:
            key = tuple(right.get(name) for name in step.right_on)
            index.setdefault(key, []).append(right)
        right_names = (
            list(step.right_columns)
            if step.right_columns is not None
            else sorted({key for row in right_rows for key in row})
        )
        right_names = [name for name in right_names if name not in step.right_on]
        result = []
        for left in rows:
            key = tuple(left.get(name) for name in step.left_on)
            matches = index.get(key, [])
            if not matches:
                if step.how == "left":
                    merged = dict(left)
                    for name in right_names:
                        merged.setdefault(f"{step.prefix}{name}", None)
                    result.append(merged)
                continue
            for right in matches:
                merged = dict(left)
                for name in right_names:
                    target = f"{step.prefix}{name}"
                    if target not in merged:
                        merged[target] = right.get(name)
                result.append(merged)
        return result
    raise ContractViolationError(f"未知变换步骤: {type(step).__name__}")


def _condition_reference_time(
    reference_time: datetime | None, fallback: datetime
) -> datetime:
    moment = reference_time or fallback
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def evaluate_expectation(
    expectation: Expectation,
    layer_id: str,
    rows: list[dict[str, Any]],
    *,
    reference_time: datetime | None,
    fallback_time: datetime,
) -> ExpectationResult:
    kind = expectation.type
    params = expectation.params
    total = len(rows)

    def result(
        passed: bool, observed: dict[str, Any], message: str
    ) -> ExpectationResult:
        return ExpectationResult(
            expectation_id=expectation.expectation_id,
            layer_id=layer_id,
            type=kind,
            column=expectation.column,
            severity=expectation.severity,
            status="passed" if passed else "failed",
            observed=observed,
            message=message,
        )

    if kind == ExpectationType.NOT_NULL:
        null_count = sum(1 for row in rows if row.get(expectation.column) is None)
        max_null = int(params.get("max_null_count", 0))
        passed = null_count <= max_null
        message = (
            f"字段 {expectation.column} 空值 {null_count} 个（允许 {max_null}）"
        )
        return result(
            passed,
            {"row_count": total, "null_count": null_count, "max_null_count": max_null},
            message,
        )

    if kind == ExpectationType.UNIQUE:
        keys = expectation.columns
        seen: set[tuple[Any, ...]] = set()
        duplicates = 0
        for row in rows:
            key = tuple(
                json.dumps(row.get(name), ensure_ascii=False, sort_keys=True)
                for name in keys
            )
            if key in seen:
                duplicates += 1
            else:
                seen.add(key)
        max_duplicates = int(params.get("max_duplicates", 0))
        passed = duplicates <= max_duplicates
        message = f"字段 {','.join(keys)} 重复行 {duplicates}（允许 {max_duplicates}）"
        return result(
            passed,
            {
                "row_count": total,
                "distinct_keys": len(seen),
                "duplicates": duplicates,
                "max_duplicates": max_duplicates,
            },
            message,
        )

    if kind == ExpectationType.RANGE:
        minimum = params.get("min")
        maximum = params.get("max")
        violations = 0
        for row in rows:
            number = _to_number(row.get(expectation.column))
            if number is None:
                violations += 1
                continue
            if minimum is not None and number < minimum:
                violations += 1
            elif maximum is not None and number > maximum:
                violations += 1
        allowed = int(params.get("max_violations", 0))
        passed = violations <= allowed
        message = (
            f"字段 {expectation.column} 越界 {violations} 行（允许 {allowed}）"
        )
        return result(
            passed,
            {
                "row_count": total,
                "violations": violations,
                "max_violations": allowed,
                "min": minimum,
                "max": maximum,
            },
            message,
        )

    if kind == ExpectationType.REGEX:
        pattern = re.compile(str(params["pattern"]))
        violations = 0
        for row in rows:
            value = row.get(expectation.column)
            if not isinstance(value, str) or pattern.search(value) is None:
                violations += 1
        allowed = int(params.get("max_violations", 0))
        passed = violations <= allowed
        message = (
            f"字段 {expectation.column} 正则不匹配 {violations} 行（允许 {allowed}）"
        )
        return result(
            passed,
            {
                "row_count": total,
                "violations": violations,
                "max_violations": allowed,
                "pattern": params["pattern"],
            },
            message,
        )

    if kind == ExpectationType.ACCEPTED_VALUES:
        accepted = list(params["values"])
        violations = sum(
            1 for row in rows if row.get(expectation.column) not in accepted
        )
        allowed = int(params.get("max_violations", 0))
        passed = violations <= allowed
        message = (
            f"字段 {expectation.column} 非法取值 {violations} 行（允许 {allowed}）"
        )
        return result(
            passed,
            {
                "row_count": total,
                "violations": violations,
                "max_violations": allowed,
                "values": accepted,
            },
            message,
        )

    if kind == ExpectationType.ROW_COUNT:
        minimum = params.get("min")
        maximum = params.get("max")
        passed = (
            (minimum is None or total >= minimum)
            and (maximum is None or total <= maximum)
        )
        message = f"行数 {total}（范围 {minimum}..{maximum}）"
        return result(
            passed,
            {
                "row_count": total,
                "min": minimum,
                "max": maximum,
            },
            message,
        )

    if kind == ExpectationType.FRESHNESS:
        max_age = float(params["max_age_minutes"])
        reference = _condition_reference_time(reference_time, fallback_time)
        timestamps: list[datetime] = []
        parse_errors = 0
        for row in rows:
            parsed = _parse_timestamp(row.get(expectation.column))
            if parsed is None:
                parse_errors += 1
            else:
                timestamps.append(parsed)
        if not timestamps:
            return result(
                False,
                {
                    "row_count": total,
                    "parse_errors": parse_errors,
                    "max_age_minutes": max_age,
                },
                f"字段 {expectation.column} 无有效时间戳",
            )
        latest = max(timestamps)
        age_minutes = (reference - latest).total_seconds() / 60.0
        passed = parse_errors == 0 and age_minutes <= max_age
        message = (
            f"最新时间 {latest.isoformat()} 距参考时间 {age_minutes:.2f} 分钟"
            f"（允许 {max_age} 分钟，解析失败 {parse_errors} 行）"
        )
        return result(
            passed,
            {
                "row_count": total,
                "parse_errors": parse_errors,
                "latest_timestamp": latest.isoformat(),
                "age_minutes": age_minutes,
                "max_age_minutes": max_age,
            },
            message,
        )

    raise ContractViolationError(f"未知 expectation 类型: {kind}")


def execute_pipeline(
    definition: PipelineDefinition,
    records: list[dict[str, Any]],
    *,
    logical_date: datetime | None = None,
    executed_at: datetime,
) -> PipelineOutcome:
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ContractViolationError(f"连接器返回的第 {index + 1} 条记录不是对象")
    reference_time = logical_date or executed_at
    ingested_at = reference_time.isoformat()
    computed_layers: dict[str, list[dict[str, Any]]] = {}
    layer_outcomes: list[LayerOutcome] = []
    expectation_results: list[ExpectationResult] = []
    layer_results: list[LayerResult] = []

    previous_layer_id: str | None = None
    for index, layer in enumerate(definition.layers):
        if index == 0:
            source_layer = None
            input_rows = [dict(record, _ingested_at=ingested_at) for record in records]
        else:
            source_layer = layer.source_layer or previous_layer_id
            if source_layer not in computed_layers:
                raise ContractViolationError(
                    f"层 {layer.layer_id} 的 source_layer 无效: {source_layer}"
                )
            input_rows = [dict(row) for row in computed_layers[source_layer]]

        current = input_rows
        for step in layer.operations:
            current = _apply_step(current, step, computed_layers)
        computed_layers[layer.layer_id] = current
        layer_outcomes.append(
            LayerOutcome(
                layer_id=layer.layer_id,
                layer=layer.layer,
                source_layer=source_layer,
                input_rows=len(input_rows),
                output_rows=len(current),
                operations=len(layer.operations),
                rows=current,
            )
        )
        layer_results.append(
            LayerResult(
                layer_id=layer.layer_id,
                layer=layer.layer,
                source_layer=source_layer,
                input_rows=len(input_rows),
                output_rows=len(current),
                operations=len(layer.operations),
            )
        )
        for expectation in layer.expectations:
            expectation_results.append(
                evaluate_expectation(
                    expectation,
                    layer.layer_id,
                    current,
                    reference_time=logical_date,
                    fallback_time=executed_at,
                )
            )
        previous_layer_id = layer.layer_id

    return PipelineOutcome(
        layers=layer_outcomes,
        expectations=expectation_results,
        layer_results=layer_results,
    )
