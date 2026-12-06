"""密码登录防护：审计写入、失败计数与账号锁定。

MFA 由外部 IdP（用户中心 OIDC）承担；本地密码登录只做爆破防护，
生产环境必须走 OIDC，避免平台侧重复实现 TOTP。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from core.governance.audit import AuditTrail

LOGIN_TOOL = "auth.password"


@dataclass(frozen=True)
class LoginFailure:
    count: int
    locked_until: datetime | None


class LoginSecurity:
    """按用户名记录失败次数；达到阈值后锁定，直到窗口结束。"""

    def __init__(
        self,
        audit: AuditTrail,
        *,
        threshold: int = 5,
        lock_minutes: int = 15,
    ) -> None:
        if threshold < 1:
            raise ValueError("threshold 必须为正整数")
        self._audit = audit
        self._threshold = threshold
        self._lock_window = timedelta(minutes=lock_minutes)
        self._failures: dict[str, LoginFailure] = {}

    def locked_until(self, username: str) -> datetime | None:
        """返回锁定截止时间；未锁定或窗口已过返回 None。"""
        record = self._failures.get(username)
        if record is None or record.locked_until is None:
            return None
        if record.locked_until <= datetime.now(timezone.utc):
            self._failures.pop(username, None)
            return None
        return record.locked_until

    async def record_success(self, username: str, tenant: str) -> None:
        self._failures.pop(username, None)
        await self._audit.record(
            subject=username,
            tenant=tenant,
            tool=LOGIN_TOOL,
            param_summary={"username": username},
            decision="allow",
            reason="",
            provenance_ids=[],
            duration_ms=0,
        )

    async def record_failure(self, username: str, reason: str) -> None:
        previous = self._failures.get(username)
        count = (previous.count if previous else 0) + 1
        locked_until = None
        if count >= self._threshold:
            locked_until = datetime.now(timezone.utc) + self._lock_window
        self._failures[username] = LoginFailure(count=count, locked_until=locked_until)
        await self._audit.record(
            subject=username,
            tenant="-",
            tool=LOGIN_TOOL,
            param_summary={"username": username},
            decision="deny",
            reason=reason,
            provenance_ids=[],
            duration_ms=0,
        )
