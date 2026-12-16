"""声明式管线的调度表达式：标准 5 字段 cron 解析、匹配与下一次触发时间计算。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class CronExpression:
    raw: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    day_restricted: bool
    weekday_restricted: bool


_RANGES: tuple[tuple[str, int, int], ...] = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day", 1, 31),
    ("month", 1, 12),
    ("weekday", 0, 6),
)


def _parse_field(field: str, minimum: int, maximum: int, *, weekday: bool = False) -> tuple[frozenset[int], bool]:
    values: set[int] = set()
    restricted = field != "*"
    for part in field.split(","):
        if not part:
            raise ValueError(f"cron 字段包含空片段: {field}")
        step = 1
        base = part
        if "/" in part:
            base, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) <= 0:
                raise ValueError(f"cron 步长无效: {part}")
            step = int(step_text)
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            start_text, end_text = base.split("-", 1)
            if not start_text.isdigit() or not end_text.isdigit():
                raise ValueError(f"cron 范围无效: {part}")
            start, end = int(start_text), int(end_text)
        else:
            if not base.isdigit():
                raise ValueError(f"cron 数值无效: {part}")
            start = int(base)
            end = maximum if "/" in part else start
        if weekday:
            if start == 7:
                start = 0
            if end == 7:
                end = 0
        if start < minimum or end > maximum or start > end:
            raise ValueError(f"cron 取值越界: {part}")
        values.update(range(start, end + 1, step))
    return frozenset(values), restricted


def parse_cron(expression: str) -> CronExpression:
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("cron 表达式必须为 5 个字段: 分 时 日 月 周")
    parsed: list[frozenset[int]] = []
    restricted_flags: list[bool] = []
    for index, (field, (_, minimum, maximum)) in enumerate(zip(fields, _RANGES)):
        values, restricted = _parse_field(
            field, minimum, maximum, weekday=index == 4
        )
        parsed.append(values)
        restricted_flags.append(restricted)
    return CronExpression(
        raw=" ".join(fields),
        minutes=parsed[0],
        hours=parsed[1],
        days=parsed[2],
        months=parsed[3],
        weekdays=parsed[4],
        day_restricted=restricted_flags[2],
        weekday_restricted=restricted_flags[4],
    )


def validate_cron(expression: str) -> str:
    try:
        parse_cron(expression)
    except ValueError as exc:
        raise ValueError(f"cron 表达式非法: {exc}") from exc
    return " ".join(expression.split())


def _date_matches(expr: CronExpression, moment: datetime) -> bool:
    if moment.month not in expr.months:
        return False
    dom_ok = moment.day in expr.days
    # Python weekday(): Monday=0..Sunday=6; cron weekday: Sunday=0..Saturday=6
    cron_weekday = (moment.weekday() + 1) % 7
    dow_ok = cron_weekday in expr.weekdays
    if expr.day_restricted and expr.weekday_restricted:
        return dom_ok or dow_ok
    if expr.day_restricted:
        return dom_ok
    if expr.weekday_restricted:
        return dow_ok
    return True


def cron_matches(expression: str, moment: datetime) -> bool:
    match = re.fullmatch(r"\*?.*", expression)
    if match is None:
        return False
    expr = parse_cron(expression)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (
        _date_matches(expr, moment)
        and moment.hour in expr.hours
        and moment.minute in expr.minutes
    )


def next_run_after(expression: str, after: datetime) -> datetime:
    expr = parse_cron(expression)
    if after.tzinfo is None:
        after = after.replace(tzinfo=timezone.utc)
    start = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for day_offset in range(370):
        day = (start + timedelta(days=day_offset)).date()
        anchor = datetime(day.year, day.month, day.day, tzinfo=start.tzinfo)
        if not _date_matches(expr, anchor):
            continue
        for hour in sorted(expr.hours):
            for minute in sorted(expr.minutes):
                candidate = anchor.replace(hour=hour, minute=minute)
                if candidate >= start:
                    return candidate
    raise ValueError("cron 表达式在一年内没有可触发的下一次时间")


def normalize_timezone(name: str) -> str:
    if name.upper() in {"UTC", "Z", "ETC/UTC", "GMT"}:
        return "UTC"
    try:
        ZoneInfo(name)
    except Exception as exc:
        raise ValueError(f"未知时区: {name}") from exc
    return name


def resolve_timezone(name: str) -> timezone | ZoneInfo:
    normalized = normalize_timezone(name)
    if normalized == "UTC":
        return timezone.utc
    return ZoneInfo(normalized)
