"""三要素熔断器：权限拒绝 / 注入命中 / 预算超限，窗口内计数达阈值即熔断并拒绝后续执行。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from core.security.config import CircuitBreakerSettings

FACTORS = ("permission_denied", "injection", "budget_exceeded")


def _utc(moment: datetime | None) -> datetime:
    if moment is None:
        return datetime.now(timezone.utc)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class ThreeFactorCircuitBreaker:
    def __init__(self, store: Any, settings: CircuitBreakerSettings) -> None:
        self._store = store
        self._settings = settings

    @property
    def settings(self) -> CircuitBreakerSettings:
        return self._settings

    def record(
        self,
        *,
        tenant: str,
        scope: str,
        factor: str,
        detail: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if factor not in FACTORS:
            raise ValueError(f"未知熔断因子: {factor}")
        moment = _utc(now)
        self._store.add_circuit_event(
            tenant=tenant,
            scope=scope,
            factor=factor,
            detail=dict(detail or {}),
            created_at=moment,
        )
        return self.state(tenant=tenant, scope=scope, now=moment)

    def state(
        self, *, tenant: str, scope: str, now: datetime | None = None
    ) -> dict[str, Any]:
        moment = _utc(now)
        last_reset = self._store.last_circuit_reset(tenant=tenant, scope=scope)
        window_start = moment - timedelta(minutes=self._settings.window_minutes)
        since = max(window_start, last_reset) if last_reset is not None else window_start
        events = self._store.list_circuit_events(
            tenant=tenant, scope=scope, since=since
        )
        counts = {factor: 0 for factor in FACTORS}
        for event in events:
            factor = event.get("factor")
            if factor in counts:
                counts[factor] += 1
        thresholds = {
            factor: self._settings.threshold_for(factor) for factor in FACTORS
        }
        tripped_factors = [
            factor for factor in FACTORS if counts[factor] >= thresholds[factor]
        ]
        is_open = bool(tripped_factors)
        return {
            "tenant": tenant,
            "scope": scope,
            "open": is_open,
            "tripped_factors": tripped_factors,
            "factors": counts,
            "thresholds": thresholds,
            "window_minutes": self._settings.window_minutes,
            "window_start": since.isoformat(),
            "last_reset_at": last_reset.isoformat() if last_reset else None,
            "checked_at": moment.isoformat(),
        }

    def reset(
        self,
        *,
        tenant: str,
        scope: str,
        actor: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = _utc(now)
        self._store.add_circuit_reset(
            tenant=tenant, scope=scope, actor=actor, created_at=moment
        )
        return self.state(tenant=tenant, scope=scope, now=moment)
