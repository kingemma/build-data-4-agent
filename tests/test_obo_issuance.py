"""OBO token 签发入口：scope 求交与租户边界。"""

from __future__ import annotations

from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.context_gateway import bootstrap_gateway


async def _client(monkeypatch, tmp_path):
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", "test-secret-with-32-bytes-minimum-length!")
    gateway = await bootstrap_gateway()
    real_registry = admin_app_module.IdentityRegistry
    monkeypatch.setattr(
        admin_app_module, "IdentityRegistry",
        lambda *a, **k: real_registry(tmp_path / "identities.json"),
    )
    return TestClient(create_admin_app(gateway)), gateway


async def test_obo_endpoint_issues_scoped_token(monkeypatch, tmp_path):
    client, gateway = await _client(monkeypatch, tmp_path)
    headers = {"X-Auth-Token": "token-admin"}

    response = client.post(
        "/api/v1/auth/obo",
        headers=headers,
        json={
            "subject": "user-1",
            "scopes": ["sales:read", "admin:read"],
            "actor_scopes": ["admin:read", "admin:write"],
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token_type"] == "Bearer"
    assert body["effective_scopes"] == ["admin:read"]
    identity = gateway.service._permissions.resolve(body["access_token"])
    assert identity.subject == "admin"
    assert identity.tenant == "acme"
    assert identity.on_behalf_of is not None
    assert identity.on_behalf_of.subject == "user-1"
    assert identity.scopes == frozenset({"admin:read"})
    await gateway.service._audit.close()


async def test_obo_endpoint_rejects_escalation_and_cross_tenant(monkeypatch, tmp_path):
    client, gateway = await _client(monkeypatch, tmp_path)
    headers = {"X-Auth-Token": "token-admin"}

    escalated = client.post(
        "/api/v1/auth/obo",
        headers=headers,
        json={"subject": "user-1", "scopes": ["sales:read"], "actor_scopes": ["sales:read"]},
    )
    assert escalated.status_code == 403

    cross_tenant = client.post(
        "/api/v1/auth/obo",
        headers=headers,
        json={"subject": "user-1", "tenant": "beta", "scopes": ["sales:read"]},
    )
    assert cross_tenant.status_code == 403
    await gateway.service._audit.close()
