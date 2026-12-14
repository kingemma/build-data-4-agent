"""原始 payload 存储抽象。对应 PRD 的 S3 兼容对象存储。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol


class PayloadStore(Protocol):
    async def load(self, ref: str) -> dict[str, Any]: ...


class InMemoryPayloadStore:
    def __init__(self, payloads: dict[str, dict[str, Any]] | None = None) -> None:
        self._payloads = dict(payloads or {})

    def add(self, ref: str, payload: dict[str, Any]) -> None:
        self._payloads[ref] = payload

    async def load(self, ref: str) -> dict[str, Any]:
        if ref not in self._payloads:
            raise KeyError(f"payload 不存在: {ref}")
        return dict(self._payloads[ref])

class FilePayloadStore:
    """文件型 payload 存储：ref 经哈希映射到数据目录下的 JSON 文件，重启不丢。"""

    def __init__(self, directory: str | Path) -> None:
        self._directory = Path(directory) / "payloads"
        self._directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _key(ref: str) -> str:
        import hashlib

        return hashlib.sha256(ref.encode("utf-8")).hexdigest() + ".json"

    def add(self, ref: str, payload: dict[str, Any]) -> None:
        target = self._directory / self._key(ref)
        temporary = target.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        temporary.replace(target)

    async def load(self, ref: str) -> dict[str, Any]:
        target = self._directory / self._key(ref)
        if not target.exists():
            raise KeyError(f"payload 不存在: {ref}")
        with target.open(encoding="utf-8") as handle:
            return json.load(handle)
