"""P2 韧性：retry、健康状态与 degraded 降级返回。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from adapters.business_system.fixture_adapter import FixtureBusinessSystemAdapter
from core.errors import (
    AuthExpiredAdapterError,
    FatalAdapterError,
    RetryableAdapterError,
)
from core.models import HealthStatus, SourceType, UnifiedEvent


class FlakyAdapter:
    source_id = "test:flaky"
    source_type = SourceType.BUSINESS_SYSTEM

    def __init__(self) -> None:
        self.calls = 0

    async def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        self.calls += 1
        if self.calls < 2:
            raise RetryableAdapterError("临时故障", source_id=self.source_id)
        async for event in FixtureBusinessSystemAdapter().fetch(cursor):
            yield event

    def health_check(self) -> HealthStatus:
        return HealthStatus.OK


class AuthExpiringAdapter:
    source_id = "test:auth-expiring"
    source_type = SourceType.BUSINESS_SYSTEM

    def __init__(self) -> None:
        self.calls = 0

    async def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        self.calls += 1
        if self.calls == 1:
            raise AuthExpiredAdapterError("凭据过期", source_id=self.source_id)
        async for event in FixtureBusinessSystemAdapter().fetch(cursor):
            yield event

    def health_check(self) -> HealthStatus:
        return HealthStatus.OK


class FatalAdapter:
    source_id = "test:fatal"
    source_type = SourceType.BUSINESS_SYSTEM

    async def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        raise FatalAdapterError("不可恢复", source_id=self.source_id)
        yield

    def health_check(self) -> HealthStatus:
        return HealthStatus.OK


async def test_retryable_failure_is_retried_and_marked_ok(gateway):
    adapter = FlakyAdapter()
    count = await gateway.service.ingest(adapter)
    assert count == 6
    assert adapter.calls == 2
    assert gateway.service._health.status(adapter.source_id) == HealthStatus.OK


async def test_fatal_failure_marks_source_down(gateway):
    with pytest.raises(FatalAdapterError):
        await gateway.service.ingest(FatalAdapter())
    assert gateway.service._health.status("test:fatal") == HealthStatus.DOWN


async def test_auth_expired_triggers_refresh_and_retry(gateway):
    adapter = AuthExpiringAdapter()
    refreshes: list[str] = []

    async def refresh(source_id: str) -> None:
        refreshes.append(source_id)

    gateway.service._auth_refresh.register(adapter.source_id, refresh)
    count = await gateway.service.ingest(adapter)
    assert count == 6
    assert refreshes == [adapter.source_id]
    assert adapter.calls == 2


async def test_auth_expired_without_refresh_fails_closed(gateway):
    with pytest.raises(AuthExpiredAdapterError):
        await gateway.service.ingest(AuthExpiringAdapter())


class UnhealthyAdapter:
    source_id = "test:unhealthy"
    source_type = SourceType.BUSINESS_SYSTEM

    def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        raise AssertionError("健康探针不应触发 fetch")
        yield

    def health_check(self) -> HealthStatus:
        return HealthStatus.DOWN


async def test_probe_health_marks_down_source(gateway):
    result = await gateway.service.probe_health([UnhealthyAdapter()])
    assert result == {"test:unhealthy": HealthStatus.DOWN}
    assert gateway.service._health.status("test:unhealthy") == HealthStatus.DOWN


async def test_search_returns_persisted_facts_with_degraded_flag(gateway):
    service = gateway.service
    service._health.mark(
        "airbyte:salesforce:orders", HealthStatus.DOWN, "上游不可用"
    )
    package = await service.search_context("订单", "token-sales-read")
    assert package["facts"]
    assert package["degraded"] is True
    assert "airbyte:salesforce:orders" in package["degraded_sources"]
