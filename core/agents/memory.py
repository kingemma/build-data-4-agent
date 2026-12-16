"""四层记忆服务：L1 工作记忆、L2 短期情景、L3 长期结构化、L4 共享知识。

全部按 tenant + workspace 隔离；L1 需 session_id；L3 按 key 版本化；L4 只能经 Owner 审核写入。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import ValidationError

from core.agents.models import MemoryEntry, MemoryLayer, new_id
from core.agents.store import AgentRuntimeStore
from core.errors import ContractViolationError, PermissionDeniedError, PlatformError

DEFAULT_WORKSPACE = "sales"

LAYER_LABELS: dict[MemoryLayer, str] = {
    MemoryLayer.WORKING: "L1 工作记忆",
    MemoryLayer.EPISODIC: "L2 短期情景记忆",
    MemoryLayer.LONG_TERM: "L3 长期结构化记忆",
    MemoryLayer.SHARED: "L4 共享知识",
}
LAYER_DESCRIPTIONS: dict[MemoryLayer, str] = {
    MemoryLayer.WORKING: "会话内工作记忆，按 session_id 隔离，默认 1 小时过期",
    MemoryLayer.EPISODIC: "短期情景记忆（运行摘要等），按 workspace 隔离，默认 24 小时过期",
    MemoryLayer.LONG_TERM: "长期结构化记忆，按 key 版本化，保留历史版本",
    MemoryLayer.SHARED: "跨工作区共享知识，写入需 Owner 审核，仅按显式共享范围可见",
}
DEFAULT_TTL_SECONDS: dict[MemoryLayer, int | None] = {
    MemoryLayer.WORKING: 3600,
    MemoryLayer.EPISODIC: 86400,
    MemoryLayer.LONG_TERM: None,
    MemoryLayer.SHARED: None,
}

_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{1,2}")


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_time(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _utc(value)
    if not isinstance(value, str):
        raise PlatformError("时间参数必须为 ISO8601 字符串", code="INVALID_PARAMETER")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PlatformError(f"时间格式无效: {value}", code="INVALID_PARAMETER") from exc
    return _utc(parsed)


def _query_terms(query: str) -> list[str]:
    return [term for term in _TOKEN_PATTERN.findall(query.casefold()) if term]


def _make_entry(**kwargs: Any) -> MemoryEntry:
    try:
        return MemoryEntry(**kwargs)
    except ValidationError as exc:
        raise ContractViolationError(f"记忆条目校验失败: {exc}") from exc


class MemoryService:
    def __init__(
        self,
        *,
        audit: Any,
        store: AgentRuntimeStore | None = None,
    ) -> None:
        self._audit = audit
        self._store = store or AgentRuntimeStore()

    @property
    def store(self) -> AgentRuntimeStore:
        return self._store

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

    @staticmethod
    def _coerce_layer(layer: MemoryLayer | str) -> MemoryLayer:
        try:
            return layer if isinstance(layer, MemoryLayer) else MemoryLayer(layer)
        except ValueError as exc:
            raise PlatformError(f"未知记忆层: {layer}", code="INVALID_PARAMETER") from exc

    @staticmethod
    def _visible(entry: MemoryEntry, workspace: str) -> bool:
        if entry.layer is MemoryLayer.SHARED:
            if entry.workspace == workspace or entry.source_workspace == workspace:
                return True
            return (
                "*" in entry.shared_workspaces
                or workspace in entry.shared_workspaces
            )
        return entry.workspace == workspace

    async def write(
        self,
        *,
        tenant: str,
        workspace: str,
        layer: MemoryLayer | str,
        content: str,
        actor: str,
        session_id: str = "",
        key: str = "",
        data: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        importance: float = 0.5,
        ttl_seconds: int | None = None,
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        source_run_id: str = "",
        now: datetime | None = None,
    ) -> MemoryEntry:
        target_layer = self._coerce_layer(layer)
        moment = _utc(now)
        if target_layer is MemoryLayer.SHARED:
            raise PermissionDeniedError("L4 共享记忆写入必须经 Owner 审批")
        if workspace == "*" or not workspace.strip():
            raise PlatformError("写入记忆必须指定具体 workspace", code="MEMORY_SCOPE_REQUIRED")
        if target_layer is MemoryLayer.WORKING and not session_id.strip():
            raise PlatformError("L1 工作记忆必须指定 session_id", code="MEMORY_SCOPE_REQUIRED")
        if target_layer is MemoryLayer.LONG_TERM and not key.strip():
            raise PlatformError("L3 长期记忆必须指定 key", code="MEMORY_KEY_REQUIRED")
        effective_ttl = ttl_seconds if ttl_seconds is not None else DEFAULT_TTL_SECONDS[target_layer]
        expires_at = (
            moment + timedelta(seconds=effective_ttl)
            if effective_ttl is not None
            else None
        )
        version = 1
        supersedes = ""
        effective_valid_from = _utc(valid_from) if valid_from is not None else None
        if target_layer is MemoryLayer.LONG_TERM:
            prior = self._store.find_latest_memory_key(
                tenant, workspace, target_layer.value, key.strip()
            )
            if prior is not None:
                version = prior.version + 1
                supersedes = prior.memory_id
                if effective_valid_from is None:
                    effective_valid_from = moment
                if prior.valid_to is None or prior.valid_to > moment:
                    closed = prior.model_copy(
                        update={"valid_to": moment, "updated_at": moment}
                    )
                    self._store.save_memory(closed)
        entry = _make_entry(
            memory_id=new_id("mem"),
            tenant=tenant,
            workspace=workspace,
            layer=target_layer,
            session_id=session_id.strip(),
            key=key.strip(),
            content=content,
            data=dict(data or {}),
            tags=list(dict.fromkeys(tag.strip() for tag in (tags or []) if tag.strip())),
            importance=importance,
            ttl_seconds=effective_ttl,
            expires_at=expires_at,
            valid_from=effective_valid_from,
            valid_to=_utc(valid_to) if valid_to is not None else None,
            version=version,
            supersedes=supersedes,
            created_by=actor,
            created_at=moment,
            updated_at=moment,
            source_run_id=source_run_id,
        )
        self._store.save_memory(entry)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="memory_write",
            params={
                "memory_id": entry.memory_id,
                "layer": entry.layer.value,
                "workspace": entry.workspace,
                "session_id": entry.session_id,
                "key": entry.key,
                "version": entry.version,
            },
            provenance_ids=[f"memory://{entry.layer.value}/{entry.memory_id}"],
        )
        return entry

    async def write_shared(
        self,
        *,
        tenant: str,
        source_workspace: str,
        content: str,
        actor: str,
        approved_by: str,
        shared_workspaces: list[str],
        data: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        importance: float = 0.5,
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        source_memory_id: str = "",
        now: datetime | None = None,
    ) -> MemoryEntry:
        if not approved_by:
            raise PermissionDeniedError("L4 共享记忆必须有 Owner 审批人")
        moment = _utc(now)
        cleaned_workspaces = list(dict.fromkeys(item.strip() for item in shared_workspaces if item.strip()))
        entry = _make_entry(
            memory_id=new_id("mem"),
            tenant=tenant,
            workspace=source_workspace,
            layer=MemoryLayer.SHARED,
            content=content,
            data=dict(data or {}),
            tags=list(dict.fromkeys(tag.strip() for tag in (tags or []) if tag.strip())),
            importance=importance,
            valid_from=_utc(valid_from) if valid_from is not None else moment,
            valid_to=_utc(valid_to) if valid_to is not None else None,
            version=1,
            created_by=actor,
            approved_by=approved_by,
            created_at=moment,
            updated_at=moment,
            source_memory_id=source_memory_id,
            source_workspace=source_workspace,
            shared_workspaces=cleaned_workspaces,
        )
        self._store.save_memory(entry)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="memory_share",
            params={
                "memory_id": entry.memory_id,
                "source_workspace": source_workspace,
                "shared_workspaces": cleaned_workspaces,
                "approved_by": approved_by,
            },
            provenance_ids=[f"memory://{entry.layer.value}/{entry.memory_id}"],
        )
        return entry

    async def search(
        self,
        *,
        tenant: str,
        workspace: str,
        query: str = "",
        layers: list[MemoryLayer | str] | None = None,
        session_id: str | None = None,
        key: str | None = None,
        tags: list[str] | None = None,
        as_of: datetime | None = None,
        limit: int = 20,
        include_expired: bool = False,
        include_history: bool = False,
        now: datetime | None = None,
    ) -> list[MemoryEntry]:
        moment = _utc(now)
        reference = _utc(as_of) if as_of is not None else moment
        allowed_layers = (
            {self._coerce_layer(item) for item in layers} if layers else None
        )
        entries = self._store.list_memory(tenant)
        superseded: set[str] = set()
        for entry in entries:
            if entry.supersedes:
                superseded.add(entry.supersedes)
        tag_filter = [tag.strip() for tag in (tags or []) if tag.strip()]
        terms = _query_terms(query)
        scored: list[tuple[float, MemoryEntry]] = []
        for entry in entries:
            if not self._visible(entry, workspace):
                continue
            if allowed_layers is not None and entry.layer not in allowed_layers:
                continue
            if entry.layer is MemoryLayer.WORKING:
                if not session_id or entry.session_id != session_id:
                    continue
            if key and entry.key != key:
                continue
            if tag_filter and not all(tag in entry.tags for tag in tag_filter):
                continue
            if as_of is not None:
                if entry.created_at > reference:
                    continue
                if entry.valid_from is not None and entry.valid_from > reference:
                    continue
                if entry.valid_to is not None and reference > entry.valid_to:
                    continue
                if (
                    not include_expired
                    and entry.expires_at is not None
                    and entry.expires_at <= reference
                ):
                    continue
            else:
                if (
                    not include_history
                    and entry.valid_to is not None
                    and entry.valid_to <= moment
                ):
                    continue
                if (
                    not include_expired
                    and entry.expires_at is not None
                    and entry.expires_at <= moment
                ):
                    continue
                if not include_history and entry.memory_id in superseded:
                    continue
            haystack = " ".join(
                [entry.content, entry.key, " ".join(entry.tags)]
            ).casefold()
            if terms:
                overlap = sum(1 for term in terms if term in haystack)
                if overlap <= 0:
                    continue
                score = float(overlap)
            else:
                score = 1.0
            score += entry.importance * 0.5
            scored.append((score, entry))
        scored.sort(
            key=lambda pair: (
                pair[0],
                pair[1].importance,
                pair[1].created_at.timestamp(),
            ),
            reverse=True,
        )
        return [entry for _, entry in scored[: max(limit, 1)]]

    async def get_entry(
        self,
        memory_id: str,
        *,
        tenant: str,
        workspace: str,
    ) -> MemoryEntry:
        entry = self._store.get_memory(tenant, memory_id)
        if entry is None:
            raise PlatformError(f"记忆不存在: {memory_id}", code="MEMORY_NOT_FOUND")
        if not self._visible(entry, workspace):
            raise PermissionDeniedError("禁止跨工作区访问记忆")
        return entry

    async def delete_entry(
        self,
        memory_id: str,
        *,
        tenant: str,
        workspace: str,
        actor: str,
    ) -> bool:
        entry = await self.get_entry(memory_id, tenant=tenant, workspace=workspace)
        removed = self._store.delete_memory(tenant, entry.memory_id)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="memory_delete",
            params={
                "memory_id": entry.memory_id,
                "layer": entry.layer.value,
                "workspace": entry.workspace,
            },
            decision="allow" if removed else "deny",
            reason="" if removed else "记忆不存在",
            provenance_ids=[f"memory://{entry.layer.value}/{entry.memory_id}"],
        )
        return removed

    async def evict_expired(
        self,
        *,
        tenant: str,
        actor: str,
        workspace: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        moment = _utc(now)
        entries = self._store.list_memory(tenant, workspace=workspace)
        expired_ids = [
            entry.memory_id
            for entry in entries
            if entry.expires_at is not None and entry.expires_at <= moment
        ]
        removed = self._store.delete_memory_ids(tenant, expired_ids)
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="memory_evict",
            params={"workspace": workspace or "*", "removed": removed},
            provenance_ids=[f"memory://{item}" for item in expired_ids[:20]],
        )
        return {"tenant": tenant, "workspace": workspace, "removed": removed, "memory_ids": expired_ids}

    def status(self, tenant: str, workspace: str, *, now: datetime | None = None) -> dict[str, Any]:
        moment = _utc(now)
        entries = [
            entry
            for entry in self._store.list_memory(tenant)
            if self._visible(entry, workspace)
            and (entry.expires_at is None or entry.expires_at > moment)
        ]
        layers: list[dict[str, Any]] = []
        for layer in MemoryLayer:
            count = sum(1 for entry in entries if entry.layer is layer)
            layers.append(
                {
                    "layer": layer.value,
                    "label": LAYER_LABELS[layer],
                    "description": LAYER_DESCRIPTIONS[layer],
                    "default_ttl_seconds": DEFAULT_TTL_SECONDS[layer],
                    "count": count,
                }
            )
        return {
            "tenant": tenant,
            "workspace": workspace,
            "layers": layers,
            "total": len(entries),
            "checked_at": moment.isoformat(),
        }
