"""身份管理注册表：租户/成员/角色视图与令牌撤销清单。

成员与角色来自本地用户库（生产挂载外部用户库），撤销清单落到 PLATFORM_DATA_DIR。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from core.infra import env_keys


class IdentityRegistry:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            data_dir = os.getenv(env_keys.DATA_DIR)
            path = (
                Path(data_dir) / "revoked_tokens.json"
                if data_dir
                else Path(".runtime") / "revoked_tokens.json"
            )
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._write({"revoked": []})

    @staticmethod
    def token_fingerprint(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _read(self) -> dict[str, Any]:
        with self._path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def _write(self, document: dict[str, Any]) -> None:
        temporary = self._path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False)
        os.replace(temporary, self._path)

    def revoke(self, token: str) -> None:
        document = self._read()
        fingerprint = self.token_fingerprint(token)
        if fingerprint not in document["revoked"]:
            document["revoked"].append(fingerprint)
            self._write(document)

    def is_revoked(self, token: str) -> bool:
        return self.token_fingerprint(token) in self._read()["revoked"]

    def tenants(self, user_store_path: str = "config/users.json") -> list[dict[str, Any]]:
        users = self._users(user_store_path)
        seen: dict[str, dict[str, Any]] = {}
        for user in users:
            tenant = user["tenant"]
            entry = seen.setdefault(tenant, {"tenant": tenant, "member_count": 0})
            entry["member_count"] += 1
        return list(seen.values())

    def members(
        self, tenant: str, user_store_path: str = "config/users.json"
    ) -> list[dict[str, Any]]:
        return [
            {"subject": user["username"], "tenant": user["tenant"], "scopes": user["scopes"]}
            for user in self._users(user_store_path)
            if user["tenant"] == tenant
        ]

    def roles(self, user_store_path: str = "config/users.json") -> list[dict[str, Any]]:
        scopes: set[str] = set()
        for user in self._users(user_store_path):
            scopes.update(user["scopes"])
        return [{"scope": scope} for scope in sorted(scopes)]

    @staticmethod
    def _users(user_store_path: str) -> list[dict[str, Any]]:
        path = Path(user_store_path)
        if not path.exists():
            return []
        with path.open(encoding="utf-8") as handle:
            document = json.load(handle)
        return [
            {
                "username": str(item["username"]),
                "tenant": str(item["tenant"]),
                "scopes": [str(scope) for scope in item.get("scopes", [])],
            }
            for item in document.get("users", [])
        ]