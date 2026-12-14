"""权限策略持久化：scope → 可见语义视图映射，写回 config/policies.yaml。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from core.errors import ContractViolationError

SYSTEM_VIEW = "urn:metric:event_observed:v1"

DEFAULT_POLICIES: dict[str, list[str]] = {
    "sales:read": [
        "urn:metric:order_count:v1", "urn:metric:order_amount:v1", SYSTEM_VIEW,
    ],
    "timeseries:read": ["urn:metric:device_online_rate:v1", SYSTEM_VIEW],
    "video:read": ["video:*", SYSTEM_VIEW],
    "cua:read": ["trajectory:*", SYSTEM_VIEW],
}

POLICIES_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "policies.yaml"


class PolicyStore:
    """管理策略文件；不存在时返回默认策略，首次写入才落盘并原子替换。"""

    def __init__(self, path: Path = POLICIES_PATH) -> None:
        self._path = path

    def load(self) -> dict[str, list[str]]:
        if not self._path.exists():
            return {scope: list(views) for scope, views in DEFAULT_POLICIES.items()}
        with self._path.open(encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        policies = document.get("policies") if isinstance(document, dict) else None
        if not isinstance(policies, dict):
            raise ContractViolationError("策略文件格式无效: policies 必须是映射")
        return {
            str(scope): [str(view) for view in views]
            for scope, views in policies.items()
        }

    def update(self, patch: dict[str, Any]) -> dict[str, list[str]]:
        """合并策略补丁；views 必须是字符串列表，scope 名不允许为空。"""
        current = self.load()
        for scope, views in patch.items():
            if not isinstance(scope, str) or not scope.strip():
                raise ContractViolationError("scope 名不能为空")
            if not isinstance(views, list) or not all(
                isinstance(view, str) and view.strip() for view in views
            ):
                raise ContractViolationError(f"scope {scope} 的 views 必须是非空字符串列表")
            current[scope] = list(views)
        self._write({"version": "1.0.0", "policies": current})
        return current

    def replace(self, policies: dict[str, Any]) -> dict[str, list[str]]:
        """整体替换策略表，用于策略页保存完整快照。"""
        normalized: dict[str, list[str]] = {}
        for scope, views in policies.items():
            if not isinstance(scope, str) or not scope.strip():
                raise ContractViolationError("scope 名不能为空")
            if not isinstance(views, list) or not all(
                isinstance(view, str) and view.strip() for view in views
            ):
                raise ContractViolationError(f"scope {scope} 的 views 必须是非空字符串列表")
            normalized[scope] = list(views)
        self._write({"version": "1.0.0", "policies": normalized})
        return normalized

    def _write(self, document: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, self._path)
