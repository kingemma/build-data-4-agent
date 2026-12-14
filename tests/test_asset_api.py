"""资产目录 API：按 tenant 列出/注册，命名空间合法校验。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as app_module
from core.admin_api.app import create_admin_app
from core.catalog.store import AssetCatalog
from core.context_gateway import bootstrap_gateway


@pytest.fixture
async def catalog_client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", "test-secret-with-32-bytes-minimum-length!")
    gateway = await bootstrap_gateway()
    real = AssetCatalog
    monkeypatch.setattr(app_module, "AssetCatalog", lambda *a, **k: real(tmp_path / "catalog.json"))
    client = TestClient(create_admin_app(gateway))
    yield client
    await gateway.service._audit.close()


def test_assets_crud_and_namespace_validation(catalog_client):
    headers = {"X-Auth-Token": "token-admin"}
    created = catalog_client.post(
        "/api/v1/assets", headers=headers,
        json={"namespace": "analytics.sales.orders", "kind": "table", "owner": "data-team",
              "fields": {"order_id": "string"}, "tags": ["pii"], "scopes": ["sales:read"]},
    )
    assert created.status_code == 201
    assert created.json()["full_name"] == "analytics.sales.orders"

    listed = catalog_client.get("/api/v1/assets", headers=headers)
    assert listed.status_code == 200
    assert any(item["full_name"] == "analytics.sales.orders" for item in listed.json())

    detail = catalog_client.get("/api/v1/assets/analytics.sales.orders", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["tags"] == ["pii"]

    invalid = catalog_client.post(
        "/api/v1/assets", headers=headers,
        json={"namespace": "bad.namespace", "kind": "table", "owner": "x"},
    )
    assert invalid.status_code == 400
