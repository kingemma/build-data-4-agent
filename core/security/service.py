"""安全域服务：安全配置读取、三要素熔断状态/记录/重置与双引擎检测入口。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core.errors import CircuitOpenError, PermissionDeniedError
from core.security.circuit_breaker import ThreeFactorCircuitBreaker
from core.security.config import SecuritySettings, SecurityStore
from core.security.dual_engine import DualEngineGuard, DualEngineResult
from core.security.store import SecurityRuntimeStore


class SecurityService:
    def __init__(
        self,
        *,
        audit: Any,
        security_store: SecurityStore | None = None,
        runtime_store: SecurityRuntimeStore | None = None,
    ) -> None:
        self._audit = audit
        self._security = security_store or SecurityStore()
        self._runtime = runtime_store or SecurityRuntimeStore()

    @property
    def security_store(self) -> SecurityStore:
        return self._security

    @property
    def runtime_store(self) -> SecurityRuntimeStore:
        return self._runtime

    @property
    def settings(self) -> SecuritySettings:
        return self._security.load_settings()

    def breaker(self) -> ThreeFactorCircuitBreaker:
        return ThreeFactorCircuitBreaker(self._runtime, self.settings.circuit_breaker)

    def guard(self) -> DualEngineGuard:
        settings = self.settings
        return DualEngineGuard(max_scan_chars=settings.dual_engine.max_scan_chars)

    def inspect(self, text: str) -> dict[str, Any]:
        result: DualEngineResult = self.guard().inspect(text)
        return {
            "flagged": result.flagged,
            "pattern_reasons": result.pattern_reasons,
            "structural_reasons": result.structural_reasons,
            "risk_score": result.risk_score,
            "reasons": result.reasons,
        }

    async def _audit_write(
        self,
        *,
        subject: str,
        tenant: str,
        tool: str,
        params: dict[str, Any],
        decision: str = "allow",
        reason: str = "",
        provenance_ids: list[str] | None = None,
    ) -> None:
        await self._audit.record(
            subject=subject,
            tenant=tenant,
            tool=tool,
            param_summary=params,
            decision=decision,
            reason=reason,
            provenance_ids=provenance_ids or [],
            duration_ms=0,
        )

    def circuit_state(
        self, tenant: str, scope: str, *, now: datetime | None = None
    ) -> dict[str, Any]:
        return self.breaker().state(tenant=tenant, scope=scope, now=now)

    def record_event(
        self,
        tenant: str,
        scope: str,
        factor: str,
        detail: dict[str, Any] | None = None,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        return self.breaker().record(
            tenant=tenant,
            scope=scope,
            factor=factor,
            detail=detail,
            now=now,
        )

    def ensure_closed(self, tenant: str, scope: str) -> dict[str, Any]:
        state = self.circuit_state(tenant, scope)
        if state["open"]:
            raise CircuitOpenError(
                f"熔断已开启（tenant={tenant}, scope={scope}, 因子={','.join(state['tripped_factors'])}），拒绝执行",
                tenant=tenant,
                scope=scope,
                tripped_factors=state["tripped_factors"],
            )
        return state

    async def reset_circuit(
        self,
        tenant: str,
        scope: str,
        *,
        actor: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        state = self.breaker().reset(
            tenant=tenant, scope=scope, actor=actor, now=now
        )
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="security_circuit_reset",
            params={"scope": scope},
            provenance_ids=[f"circuit://{tenant}/{scope}"],
        )
        return state

    def status(self, tenant: str, *, scope: str | None = None) -> dict[str, Any]:
        settings = self.settings
        scopes = self._runtime.list_circuit_scopes(tenant)
        target_scopes = list(scopes)
        if scope and scope not in target_scopes:
            target_scopes.append(scope)
        states = [
            self.circuit_state(tenant, item) for item in sorted(set(target_scopes))
        ]
        payload: dict[str, Any] = {
            "tenant": tenant,
            "config": settings.model_dump(mode="json"),
            "scopes": states,
            "hitl_actions": list(settings.hitl.require_approval_actions),
        }
        if scope is not None:
            payload["circuit"] = self.circuit_state(tenant, scope)
        return payload

    def require_owner(self, subject: str) -> None:
        if subject != "owner":
            raise PermissionDeniedError("只有 Owner 可以重置熔断")
