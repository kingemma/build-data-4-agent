"""Volume 文件目录：视频 / CUA 等原始文件纳管，内容寻址持久化，tenant 隔离。"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import Field

from core.models import StrictModel


class VolumeFile(StrictModel):
    volume: str = Field(min_length=1)
    path: str = Field(min_length=1)
    media_type: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    storage_ref: str = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    created_by: str = ""


def normalize_volume_path(path: str) -> str:
    raw = path.replace("\\", "/").strip()
    if not raw or raw.startswith("/") or "\x00" in raw:
        raise ValueError(f"Volume 文件路径无效: {path}")
    parts = [part for part in raw.split("/") if part != ""]
    if not parts or any(part in {".", ".."} for part in parts):
        raise ValueError(f"Volume 文件路径不允许为空或包含 ..: {path}")
    if any(":" in part for part in parts):
        raise ValueError(f"Volume 文件路径不能包含盘符或冒号: {path}")
    return "/".join(parts)


class VolumeStore:
    """manifest.json 记录文件元数据，blobs/<sha256> 按内容寻址存储字节。"""

    def __init__(self, directory: str | Path) -> None:
        self._directory = Path(directory)
        self._manifest_path = self._directory / "manifest.json"
        self._blobs = self._directory / "blobs"
        self._blobs.mkdir(parents=True, exist_ok=True)
        if not self._manifest_path.exists():
            self._write({"files": {}})

    @property
    def directory(self) -> Path:
        return self._directory

    def _read(self) -> dict[str, Any]:
        with self._manifest_path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def _write(self, document: dict[str, Any]) -> None:
        temporary = self._manifest_path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False)
        os.replace(temporary, self._manifest_path)

    @staticmethod
    def _key(tenant: str, volume: str, path: str) -> str:
        return f"{tenant}::{volume}::{path}"

    @staticmethod
    def _prefix(tenant: str, volume: str) -> str:
        return f"{tenant}::{volume}::"

    def add_file(
        self,
        *,
        tenant: str,
        volume: str,
        path: str,
        content: bytes,
        media_type: str,
        metadata: dict[str, Any] | None = None,
        created_by: str = "",
    ) -> VolumeFile:
        if not tenant or not volume:
            raise ValueError("tenant 与 volume 不可为空")
        normalized = normalize_volume_path(path)
        media = (media_type or "application/octet-stream").strip()
        if not media:
            media = "application/octet-stream"
        digest = hashlib.sha256(content).hexdigest()
        blob = self._blobs / digest
        if not blob.exists():
            temporary = self._blobs / f"{digest}.tmp"
            temporary.write_bytes(content)
            os.replace(temporary, blob)
        record = VolumeFile(
            volume=volume,
            path=normalized,
            media_type=media,
            size_bytes=len(content),
            sha256=digest,
            storage_ref=f"volume://{volume}/{normalized}",
            metadata=dict(metadata or {}),
            created_at=datetime.now(timezone.utc),
            created_by=created_by,
        )
        document = self._read()
        document["files"][self._key(tenant, volume, normalized)] = record.model_dump(mode="json")
        self._write(document)
        return record

    def list_files(self, *, tenant: str, volume: str) -> list[VolumeFile]:
        prefix = self._prefix(tenant, volume)
        document = self._read()
        return [
            VolumeFile.model_validate(raw)
            for key, raw in sorted(document["files"].items())
            if key.startswith(prefix)
        ]

    def get_file(self, *, tenant: str, volume: str, path: str) -> VolumeFile | None:
        normalized = normalize_volume_path(path)
        raw = self._read()["files"].get(self._key(tenant, volume, normalized))
        return VolumeFile.model_validate(raw) if raw else None

    def read_file(self, *, tenant: str, volume: str, path: str) -> bytes:
        record = self.get_file(tenant=tenant, volume=volume, path=path)
        if record is None:
            raise KeyError(f"Volume 文件不存在: {volume}/{path}")
        blob = self._blobs / record.sha256
        if not blob.exists():
            raise KeyError(f"Volume 文件内容缺失: {record.sha256}")
        return blob.read_bytes()

    def delete_file(self, *, tenant: str, volume: str, path: str) -> bool:
        normalized = normalize_volume_path(path)
        key = self._key(tenant, volume, normalized)
        document = self._read()
        raw = document["files"].pop(key, None)
        if raw is None:
            return False
        digest = raw.get("sha256")
        still_referenced = any(
            item.get("sha256") == digest for item in document["files"].values()
        )
        self._write(document)
        if digest and not still_referenced:
            blob = self._blobs / digest
            if blob.exists():
                blob.unlink()
        return True

    def stats(self, *, tenant: str, volume: str) -> dict[str, int]:
        files = self.list_files(tenant=tenant, volume=volume)
        return {
            "file_count": len(files),
            "total_bytes": sum(item.size_bytes for item in files),
        }
