"""连接器框架：从 volume / file / http 源读取原始记录，统一输出 dict 列表。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx

from core.errors import PlatformError
from core.pipeline.models import ConnectorDefinition, ConnectorType


def parse_records_text(text: str, *, media_hint: str = "") -> list[dict[str, Any]]:
    stripped = text.lstrip("\ufeff").strip()
    if not stripped:
        return []
    lowered = media_hint.lower()
    if lowered.endswith(".jsonl") or lowered.endswith(".ndjson"):
        return _parse_jsonl(stripped)
    if lowered.endswith(".json") or stripped.startswith("[") or stripped.startswith("{"):
        try:
            document = json.loads(stripped)
        except json.JSONDecodeError:
            return _parse_jsonl(stripped)
        return _coerce_records(document)
    return _parse_jsonl(stripped)


def _parse_jsonl(text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for index, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise PlatformError(
                f"连接器输入第 {index} 行不是合法 JSON: {exc}", code="CONNECTOR_FETCH_FAILED"
            ) from exc
        if not isinstance(item, dict):
            raise PlatformError(
                f"连接器输入第 {index} 行必须为 JSON 对象", code="CONNECTOR_FETCH_FAILED"
            )
        records.append(item)
    return records


def _coerce_records(document: Any) -> list[dict[str, Any]]:
    if isinstance(document, list):
        if any(not isinstance(item, dict) for item in document):
            raise PlatformError(
                "连接器输入 JSON 数组元素必须为对象", code="CONNECTOR_FETCH_FAILED"
            )
        return [dict(item) for item in document]
    if isinstance(document, dict):
        for key in ("records", "data", "items"):
            value = document.get(key)
            if isinstance(value, list):
                return _coerce_records(value)
        return [dict(document)]
    raise PlatformError(
        "连接器输入必须为 JSON 对象/对象数组", code="CONNECTOR_FETCH_FAILED"
    )


def _resolve_dotted(document: Any, path: str) -> Any:
    current = document
    for part in path.split("."):
        if not part:
            continue
        if not isinstance(current, dict) or part not in current:
            raise PlatformError(
                f"HTTP 响应缺少records_path字段: {path}", code="CONNECTOR_FETCH_FAILED"
            )
        current = current[part]
    return current


def resolve_input_file(input_root: str | Path, relative_path: str) -> Path:
    root = Path(input_root).resolve()
    raw = relative_path.replace("\\", "/").strip()
    if not raw or raw.startswith("/") or ":" in raw:
        raise PlatformError(f"file 连接器路径非法: {relative_path}", code="CONNECTOR_FETCH_FAILED")
    parts = [part for part in raw.split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise PlatformError(f"file 连接器路径不允许包含 ..: {relative_path}", code="CONNECTOR_FETCH_FAILED")
    candidate = (root.joinpath(*parts)).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise PlatformError(
            f"file 连接器路径越界: {relative_path}", code="CONNECTOR_FETCH_FAILED"
        ) from exc
    if not candidate.is_file():
        raise PlatformError(
            f"连接器输入文件不存在: {relative_path}", code="CONNECTOR_FETCH_FAILED"
        )
    return candidate


async def fetch_connector_records(
    connector: ConnectorDefinition,
    *,
    tenant: str,
    volume_store: Any,
    input_root: str | Path,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    config = connector.config
    if connector.type == ConnectorType.VOLUME:
        if volume_store is None:
            raise PlatformError("VolumeStore 未配置", code="CONNECTOR_FETCH_FAILED")
        try:
            content = volume_store.read_file(
                tenant=tenant,
                volume=str(config["volume"]),
                path=str(config["path"]),
            )
        except KeyError as exc:
            raise PlatformError(str(exc), code="CONNECTOR_FETCH_FAILED") from exc
        except ValueError as exc:
            raise PlatformError(str(exc), code="CONNECTOR_FETCH_FAILED") from exc
        return parse_records_text(
            content.decode("utf-8", errors="strict"), media_hint=str(config["path"])
        )
    if connector.type == ConnectorType.FILE:
        target = resolve_input_file(input_root, str(config["path"]))
        return parse_records_text(
            target.read_text(encoding="utf-8"), media_hint=str(config["path"])
        )
    if connector.type == ConnectorType.HTTP:
        token_env = config.get("token_env")
        headers: dict[str, str] = {}
        if token_env:
            token = os.getenv(str(token_env))
            if not token:
                raise PlatformError(
                    f"连接器所需令牌环境变量未设置: {token_env}",
                    code="CONNECTOR_FETCH_FAILED",
                )
            headers["Authorization"] = f"Bearer {token}"
        timeout = float(config.get("timeout_seconds", 10))
        try:
            async with httpx.AsyncClient(
                timeout=timeout, transport=http_transport
            ) as client:
                response = await client.get(str(config["url"]), headers=headers)
        except httpx.HTTPError as exc:
            raise PlatformError(
                f"HTTP 连接器请求失败: {exc}", code="CONNECTOR_FETCH_FAILED"
            ) from exc
        if response.status_code >= 400:
            raise PlatformError(
                f"HTTP 连接器返回错误状态: {response.status_code}",
                code="CONNECTOR_FETCH_FAILED",
            )
        try:
            document: Any = response.json()
        except ValueError as exc:
            raise PlatformError(
                f"HTTP 连接器响应不是合法 JSON: {exc}", code="CONNECTOR_FETCH_FAILED"
            ) from exc
        records_path = config.get("records_path")
        if records_path:
            document = _resolve_dotted(document, str(records_path))
        return _coerce_records(document)
    raise PlatformError(
        f"不支持的连接器类型: {connector.type}", code="CONNECTOR_FETCH_FAILED"
    )
