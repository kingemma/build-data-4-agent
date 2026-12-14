"""开发态持久化：设置 PLATFORM_DATA_DIR 后，重启（重建 runtime）数据不丢。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.infra.config import RuntimeConfig
from core.infra.factory import build_runtime_components
from core.models import ACL, EntityRef, SourceProvenance, SourceType, UnifiedEvent


def _event(event_id: str) -> UnifiedEvent:
    now = datetime.now(timezone.utc)
    return UnifiedEvent(
        event_id=event_id,
        source_id="test:source",
        source_type=SourceType.BUSINESS_SYSTEM,
        event_time=now,
        ingest_time=now,
        entity_ref=EntityRef(type="order", id="order-x"),
        payload_schema="urn:schema:order:v1",
        payload_ref="file://test.json",
        semantic_tags=["订单"],
        provenance=SourceProvenance(
            adapter="test", connector_version="1", upstream_cursor="c"
        ),
        acl=ACL(tenant="acme", scopes=["sales:read"]),
    )


@pytest.mark.asyncio
async def test_data_dir_enables_persistent_stores_across_restart(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PLATFORM_ENV", raising=False)
    monkeypatch.setenv("PLATFORM_DATA_DIR", str(tmp_path))

    first = build_runtime_components(RuntimeConfig.from_env())
    await first.event_store.append(_event("01JQ0000000000000000000099"))
    first.payload_store.add("file://test.json", {"amount": 42})
    await first.audit.initialize()

    # 模拟进程重启：环境变量相同，重新装配 runtime，数据应仍可见。
    second = build_runtime_components(RuntimeConfig.from_env())
    found = await second.event_store.search(tenant="acme", query="", as_of=None, limit=10)
    assert any(event.event_id == "01JQ0000000000000000000099" for event in found)
    assert (await second.payload_store.load("file://test.json"))["amount"] == 42