"""文件型统一资产目录：tenant 隔离、ACL 按命名空间层级继承。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from core.catalog.models import AssetRecord, Namespace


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
