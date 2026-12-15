"""MCP 路径必须校验令牌撤销清单。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.auth_context import auth_context
from core.context_gateway import bootstrap_gateway
from core.errors import PermissionDeniedError
from core.governance.identity_registry import IdentityRegistry


async def test_revoked_token_is_rejected_on_mcp_path(monkeypatch, tmp_path):
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", "test-secret-with-32-bytes-minimum-length!")
    gateway = await bootstrap_gateway()
    registry = IdentityRegistry(tmp_path / "revoked.json")
    gateway.service._permissions._revocation_registry = registry
    monkeypatch.setattr(admin_app_module, "IdentityRegistry", lambda *a, **k: registry)
    client = TestClient(create_admin_app(gateway))

    login = client.post(
        "/api/v1/auth/password", json={"username": "analyst", "password": "analyst123"}
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]

    with auth_context(token):
        allowed = await gateway.service.search_context("订单金额")
    assert allowed["facts"]

    revoke = client.post(
        "/api/v1/tokens/revoke",
        headers={"X-Auth-Token": "token-admin"},
        json={"token": token},
    )
    assert revoke.status_code == 200

    with auth_context(token):
        with pytest.raises(PermissionDeniedError, match="撤销"):
            await gateway.service.search_context("订单金额")

    rows = await gateway.service._audit.query()
    assert any(
        row["decision"] == "deny"
        and "撤销" in row["reason"]
        and row["subject"] == "anonymous"
        for row in rows
    )
    await gateway.service._audit.close()
