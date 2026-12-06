"""离线业务系统适配器。

M0 用夹具替代 Airbyte 以跑通闭环；生产替换时只需实现同一个 SourceAdapter 协议，
下游归一、权限、审计代码无需改动。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

from core.adapter_sdk.base import SourceAdapter
from core.models import (
    ACL,
    EntityRef,
    HealthStatus,
    SourceProvenance,
    SourceType,
    UnifiedEvent,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "crm_orders.json"


class FixtureBusinessSystemAdapter:
    source_id = "airbyte:salesforce:orders"
    source_type = SourceType.BUSINESS_SYSTEM

    def __init__(self, fixture_path: Path = FIXTURE_PATH) -> None:
        with fixture_path.open(encoding="utf-8") as handle:
            self._fixture = json.load(handle)

    async def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        cursor_time = cursor
        for record in self._fixture["records"]:
            if cursor_time is not None and record["event_time"] <= cursor_time:
                continue
            event_id = record["event_id"]
            yield UnifiedEvent(
                event_id=event_id,
                source_id=self._fixture["source_id"],
                source_type=self.source_type,
                event_time=record["event_time"],
                ingest_time=record["ingest_time"],
                entity_ref=EntityRef(**record["entity"]),
                payload_schema=record["payload_schema"],
                payload_ref=f"s3://demo-bucket/raw/{event_id}.json",
                semantic_tags=record["semantic_tags"],
                provenance=SourceProvenance(
                    adapter=self._fixture["adapter"],
                    connector_version=self._fixture["connector_version"],
                    upstream_cursor=record["event_time"],
                ),
                acl=ACL(tenant=record["tenant"], scopes=record["scopes"]),
            )

    def health_check(self) -> HealthStatus:
        return HealthStatus.OK if self._fixture.get("records") else HealthStatus.DOWN
