"""从 Volume 纳管的原始文件生成统一事件（真实文件数据路径，不依赖仓库夹具）。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

from core.adapter_sdk.base import SourceAdapter
from core.catalog.volume import VolumeStore
from core.models import (
    ACL,
    EntityRef,
    HealthStatus,
    SourceProvenance,
    SourceType,
    UnifiedEvent,
)

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def deterministic_ulid(seed: str) -> str:
    """由输入种子确定生成 26 位 Crockford Base32 标识（重复摄入幂等）。"""
    value = int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:16], "big")
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value % 32])
        value //= 32
    return "".join(reversed(chars))


class VolumeMediaAdapter:
    """读取 Volume 中的 JSON/JSONL 原始记录，映射为 UnifiedEvent 并登记 payload。"""

    def __init__(
        self,
        volume_store: VolumeStore,
        *,
        tenant: str,
        volume: str,
        path: str,
        payload_store: Any | None = None,
        source_type: SourceType = SourceType.VIDEO,
        source_id: str | None = None,
        scopes: list[str] | None = None,
        adapter_name: str = "volume-media",
        connector_version: str = "1.0",
    ) -> None:
        self._tenant = tenant
        self._volume = volume
        self._path = path
        self._source_type = source_type
        self.source_id = source_id or f"volume:{volume}:{path}"
        self.source_type = source_type
        self._scopes = list(scopes or ["volume:read"])
        raw = volume_store.read_file(tenant=tenant, volume=volume, path=path)
        text = raw.decode("utf-8")
        stripped = text.strip()
        if stripped.startswith("["):
            records = json.loads(stripped)
        else:
            records = [
                json.loads(line)
                for line in stripped.splitlines()
                if line.strip()
            ]
        if not isinstance(records, list):
            raise ValueError("Volume 媒体文件必须是 JSON 数组或 JSONL")
        self._records: list[dict[str, Any]] = []
        self.payloads: dict[str, dict[str, Any]] = {}
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                raise ValueError(f"Volume 媒体记录必须是对象: 第 {index} 条")
            payload = dict(record.get("payload") or {})
            for key in ("video_ref", "trace_id"):
                if key in record and key not in payload:
                    payload[key] = record[key]
            event_id = str(
                record.get("event_id") or deterministic_ulid(f"{volume}:{path}:{index}")
            )
            payload_ref = f"volume://{volume}/{path}#{index:04d}"
            self._records.append(
                {
                    "index": index,
                    "record": record,
                    "payload": payload,
                    "event_id": event_id,
                    "payload_ref": payload_ref,
                }
            )
            self.payloads[payload_ref] = payload
            if payload_store is not None and hasattr(payload_store, "add"):
                payload_store.add(payload_ref, payload)
        self._adapter_name = adapter_name
        self._connector_version = connector_version
        self._tenant = tenant

    @property
    def event_ids(self) -> list[str]:
        return [item["event_id"] for item in self._records]

    async def fetch(self, cursor: str | None = None) -> AsyncIterator[UnifiedEvent]:
        for item in self._records:
            record = item["record"]
            payload = item["payload"]
            event_time = datetime.fromisoformat(
                str(record["event_time"]).replace("Z", "+00:00")
            ).astimezone(timezone.utc)
            ingest_raw = record.get("ingest_time")
            ingest_time = (
                datetime.fromisoformat(str(ingest_raw).replace("Z", "+00:00")).astimezone(
                    timezone.utc
                )
                if ingest_raw
                else event_time + timedelta(seconds=1)
            )
            if cursor is not None and event_time.isoformat() <= cursor:
                continue
            entity = record.get("entity") or {}
            entity_type = str(
                entity.get("type") or record.get("entity_type") or "record"
            )
            entity_id = str(
                entity.get("id")
                or record.get("entity_id")
                or payload.get("video_ref")
                or payload.get("trace_id")
                or f"{self._volume}-{item['index']}"
            )
            tags = [str(tag) for tag in record.get("semantic_tags") or []]
            for key in ("video_ref", "trace_id"):
                if payload.get(key) and str(payload[key]) not in tags:
                    tags.append(str(payload[key]))
            yield UnifiedEvent(
                event_id=item["event_id"],
                source_id=self.source_id,
                source_type=self._source_type,
                event_time=event_time,
                ingest_time=ingest_time,
                entity_ref=EntityRef(type=entity_type, id=entity_id),
                payload_schema=str(
                    record.get("payload_schema")
                    or f"urn:schema:volume_{self._source_type.value}:v1"
                ),
                payload_ref=item["payload_ref"],
                semantic_tags=tags,
                provenance=SourceProvenance(
                    adapter=self._adapter_name,
                    connector_version=self._connector_version,
                    upstream_cursor=event_time.isoformat(),
                ),
                acl=ACL(
                    tenant=str(record.get("tenant") or self._tenant),
                    scopes=list(record.get("scopes") or self._scopes),
                ),
            )

    def health_check(self) -> HealthStatus:
        return HealthStatus.OK if self._records else HealthStatus.DOWN
