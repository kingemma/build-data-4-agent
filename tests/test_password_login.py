"""用户名密码登录：PBKDF2 校验、平台 JWT、API 与权限链路。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.errors import AuthenticationError
from core.governance.policy_store import PolicyStore
from core.identity import (
    PasswordAuthService,
    hash_password,
    identity_provider_from_env,
    verify_password,
)


def configure_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PLATFORM_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("PLATFORM_ENV", raising=False)
    key = "test-password-secret-0123456789abcdefgh"
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", key)


def test_password_service_issues_resolvable_token(monkeypatch: pytest.MonkeyPatch):
    configure_env(monkeypatch)
    token = PasswordAuthService.from_env().authenticate("admin", "admin123")
    identity = identity_provider_from_env().resolve(token)
    assert identity.subject == "admin"
    assert identity.tenant == "acme"
    assert {"admin:read", "admin:write"}.issubset(identity.scopes)


def test_wrong_password_rejected(monkeypatch: pytest.MonkeyPatch):
    configure_env(monkeypatch)
    with pytest.raises(AuthenticationError, match="用户名或密码错误"):
        PasswordAuthService.from_env().authenticate("admin", "wrong")


def test_identity_source_is_password(monkeypatch: pytest.MonkeyPatch):
    configure_env(monkeypatch)
    token = PasswordAuthService.from_env().authenticate("admin", "admin123")
    assert identity_provider_from_env().resolve(token).source == "password"


def test_development_identity_source(monkeypatch: pytest.MonkeyPatch):
    configure_env(monkeypatch)
    assert identity_provider_from_env().resolve("token-sales-read").source == "development"


def test_production_requires_oidc(monkeypatch: pytest.MonkeyPatch):
    configure_env(monkeypatch)
    monkeypatch.setenv("PLATFORM_ENV", "production")
    with pytest.raises(AuthenticationError, match="必须配置 PLATFORM_OIDC_ISSUER"):
        identity_provider_from_env()


def test_production_requires_external_user_store(monkeypatch: pytest.MonkeyPatch):
    configure_env(monkeypatch)
    monkeypatch.setenv("PLATFORM_ENV", "production")
    monkeypatch.delenv("PLATFORM_USER_STORE", raising=False)
    with pytest.raises(AuthenticationError, match="PLATFORM_USER_STORE"):
        PasswordAuthService.from_env()


def test_password_hash_uses_pbkdf2():
    encoded = hash_password("bogus", iterations=1000)
    assert verify_password("bogus", encoded) is True
    assert verify_password("other", encoded) is False
    assert verify_password("bogus", "invalid") is False


def test_password_login_api_and_protected_endpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    configure_env(monkeypatch)
    monkeypatch.setattr(
        admin_app_module, "PolicyStore", lambda: PolicyStore(tmp_path / "policies.yaml")
    )
    client = TestClient(create_admin_app())

    response = client.post(
        "/api/v1/auth/password", json={"username": "admin", "password": "admin123"}
    )
    assert response.status_code == 200
    token = response.json()["access_token"]
    assert response.json()["token_type"] == "Bearer"

    protected = client.get(
        "/api/v1/evaluations", headers={"Authorization": f"Bearer {token}"}
    )
    assert protected.status_code == 200

    wrong = client.post(
        "/api/v1/auth/password", json={"username": "admin", "password": "wrong"}
    )
    assert wrong.status_code == 401

    missing = client.post("/api/v1/auth/password", json={"username": "admin"})
    assert missing.status_code == 400


def test_login_writes_audit_and_locks_after_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    configure_env(monkeypatch)
    monkeypatch.setattr(
        admin_app_module, "PolicyStore", lambda: PolicyStore(tmp_path / "policies.yaml")
    )
    app = create_admin_app()
    client = TestClient(app)
    app.state.login_security._threshold = 2

    for _ in range(2):
        response = client.post(
            "/api/v1/auth/password", json={"username": "admin", "password": "wrong"}
        )
        assert response.status_code == 401

    import asyncio

    locked = client.post(
        "/api/v1/auth/password", json={"username": "admin", "password": "admin123"}
    )
    assert locked.status_code == 429
    assert "锁定" in locked.json()["detail"]

    rows = asyncio.run(app.state.login_security._audit.query())
    login_rows = [row for row in rows if row["tool"] == "auth.password"]
    assert len(login_rows) == 2
    assert all(row["decision"] == "deny" for row in login_rows)
    assert all("password" not in row["param_summary"] for row in login_rows)
