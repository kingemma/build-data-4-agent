"""文件型统一资产目录：tenant 隔离、ACL 按命名空间层级继承。"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from core.catalog.models import AssetKind, AssetRecord, Namespace


class AssetCatalog:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._write(self._empty())

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"assets": {}, "scopes": {}}

    def _read(self) -> dict[str, Any]:
        with self._path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def _write(self, document: dict[str, Any]) -> None:
        temporary = self._path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False)
        os.replace(temporary, self._path)

    @staticmethod
    def _key(tenant: str, full_name: str) -> str:
        return f"{tenant}::{full_name}"

    def register(self, asset: AssetRecord, *, tenant: str) -> AssetRecord:
        document = self._read()
        key = self._key(tenant, asset.full_name)
        if (
            asset.kind == AssetKind.EXTERNAL
            and not asset.mirror_status
            and not asset.mirrored_at
        ):
            asset = asset.model_copy(update={"mirror_status": "pending"})
        document["assets"][key] = asset.model_dump(mode="json")
        self._write(document)
        return asset

    def get(self, full_name: str, *, tenant: str) -> AssetRecord | None:
        raw = self._read()["assets"].get(self._key(tenant, full_name))
        return AssetRecord.model_validate(raw) if raw else None

    def list(self, *, tenant: str) -> list[AssetRecord]:
        prefix = f"{tenant}::"
        return [
            AssetRecord.model_validate(raw)
            for key, raw in sorted(self._read()["assets"].items())
            if key.startswith(prefix)
        ]

    def set_scopes(self, namespace: str, *, tenant: str, scopes: list[str]) -> None:
        """为 catalog 或 catalog.schema 层级设置默认可见 scope。"""
        parts = namespace.strip().split(".")
        if len(parts) not in (1, 2, 3) or any(not part for part in parts):
            raise ValueError(f"命名空间层级无效: {namespace}")
        document = self._read()
        document["scopes"][self._key(tenant, namespace)] = list(scopes)
        self._write(document)

    def set_asset_scopes(
        self, full_name: str, *, tenant: str, scopes: list[str]
    ) -> AssetRecord | None:
        """更新单个资产的 scopes；资产不存在时返回 None。"""
        Namespace.parse(full_name)
        document = self._read()
        key = self._key(tenant, full_name)
        raw = document["assets"].get(key)
        if raw is None:
            return None
        raw["scopes"] = list(scopes)
        document["assets"][key] = raw
        self._write(document)
        return AssetRecord.model_validate(raw)

    def effective_scopes(self, full_name: str, *, tenant: str) -> set[str]:
        asset = self.get(full_name, tenant=tenant)
        if asset is None:
            return set()
        if asset.scopes:
            return set(asset.scopes)
        document = self._read()
        ns = Namespace.parse(full_name)
        for level in (ns.parent, ns.catalog):
            scopes = document["scopes"].get(self._key(tenant, level))
            if scopes:
                return set(scopes)
        return set()

    def list_scopes(self, *, tenant: str) -> dict[str, list[str]]:
        """返回租户已配置的命名空间级 scope 映射：namespace → scopes。"""
        document = self._read()
        prefix = f"{tenant}::"
        return {
            key[len(prefix):]: list(scopes)
            for key, scopes in sorted(document["scopes"].items())
            if key.startswith(prefix)
        }

    def set_mirror(
        self,
        full_name: str,
        *,
        tenant: str,
        status: str,
        mirrored_at: datetime | None = None,
    ) -> AssetRecord | None:
        """更新 external 资产的镜像状态；非 external 或资产不存在返回 None。"""
        document = self._read()
        key = self._key(tenant, full_name)
        raw = document["assets"].get(key)
        if raw is None:
            return None
        if raw.get("kind") != AssetKind.EXTERNAL.value:
            return None
        raw["mirror_status"] = status
        raw["mirrored_at"] = mirrored_at.isoformat() if mirrored_at else None
        updated = AssetRecord.model_validate(raw)
        document["assets"][key] = updated.model_dump(mode="json")
        self._write(document)
        return updated
