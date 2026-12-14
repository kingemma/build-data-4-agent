"""Admin 身份管理：租户/成员/角色枚举与令牌撤销。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.context_gateway import bootstrap_gateway


@pytest.fixture
async def admin_client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", "test-secret-with-32-bytes-minimum-length!")
    gateway = await bootstrap_gateway()
    real_registry = admin_app_module.IdentityRegistry
    monkeypatch.setattr(
        admin_app_module, "IdentityRegistry",
        lambda *a, **k: real_registry(tmp_path / "identities.json"),
    )
    client = TestClient(create_admin_app(gateway))
    yield client
    await gateway.service._audit.close()


def test_tenants_members_roles_listed(admin_client):
    headers = {"X-Auth-Token": "token-admin"}
    tenants = admin_client.get("/api/v1/tenants", headers=headers)
    assert tenants.status_code == 200
    assert "acme" in [t["tenant"] for t in tenants.json()]
    members = admin_client.get("/api/v1/tenants/acme/members", headers=headers)
    assert members.status_code == 200
    assert any(m["subject"] == "admin" for m in members.json())
    roles = admin_client.get("/api/v1/roles", headers=headers)
    assert roles.status_code == 200
    assert roles.json()


def test_revoked_token_is_rejected(admin_client):
    headers = {"X-Auth-Token": "token-admin"}
    # token-sales-read 原本可访问 evaluations? 需要 admin scope，改用撤销 admin 自己不合适；
    # 撤销一个具备 admin scope 的令牌：登录生成的本地 JWT。
    login = admin_client.post(
        "/api/v1/auth/password", json={"username": "admin", "password": "admin123"}
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    assert admin_client.get(
        "/api/v1/evaluations", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 200

    revoke = admin_client.post(
        "/api/v1/tokens/revoke", headers=headers, json={"token": token}
    )
    assert revoke.status_code == 200
    assert admin_client.get(
        "/api/v1/evaluations", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 401