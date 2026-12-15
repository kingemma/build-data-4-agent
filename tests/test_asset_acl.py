"""资产目录 ACL 接入运行时授权。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as app_module
from core.admin_api.app import create_admin_app
from core.catalog import AssetCatalog, AssetKind, AssetRecord, Namespace
from core.context_gateway import bootstrap_gateway


def _asset(full_name: str, scopes: list[str] | None = None) -> AssetRecord:
    return AssetRecord(
        namespace=Namespace.parse(full_name),
        kind=AssetKind.TABLE,
        owner="data-team",
        fields={"amount": "number"},
        scopes=scopes or [],
    )


async def test_catalog_scopes_block_fact_access(gateway, tmp_path: Path):
    catalog = AssetCatalog(tmp_path / "catalog.json")
    catalog.register(_asset("analytics.sales.orders", ["finance:read"]), tenant="acme")
    gateway.service._permissions._asset_catalog = catalog

    result = await gateway.service.search_context("订单金额", "token-sales-read")

    assert result["facts"] == []
    rows = await gateway.service._audit.query(tenant="acme")
    assert any(row["decision"] == "deny" and "资产目录" in row["reason"] for row in rows)


async def test_catalog_namespace_scopes_are_inherited(gateway, tmp_path: Path):
    catalog = AssetCatalog(tmp_path / "catalog.json")
    catalog.set_scopes("analytics.sales", tenant="acme", scopes=["sales:read"])
    catalog.register(_asset("analytics.sales.orders"), tenant="acme")
    gateway.service._permissions._asset_catalog = catalog

    result = await gateway.service.search_context("订单金额", "token-sales-read")

    assert any(fact["metric_urn"] == "urn:metric:order_amount:v1" for fact in result["facts"])


async def test_admin_api_updates_asset_scopes(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", "test-secret-with-32-bytes-minimum-length!")
    gateway = await bootstrap_gateway()
    real = AssetCatalog
    monkeypatch.setattr(app_module, "AssetCatalog", lambda *a, **k: real(tmp_path / "catalog.json"))
    client = TestClient(create_admin_app(gateway))
    headers = {"X-Auth-Token": "token-admin"}

    created = client.post(
        "/api/v1/assets",
        headers=headers,
        json={"namespace": "analytics.sales.orders", "kind": "table", "owner": "data-team"},
    )
    assert created.status_code == 201

    updated = client.patch(
        "/api/v1/assets/analytics.sales.orders/scopes",
        headers=headers,
        json={"scopes": ["finance:read"]},
    )
    assert updated.status_code == 200
    assert updated.json()["effective_scopes"] == ["finance:read"]

    detail = client.get("/api/v1/assets/analytics.sales.orders", headers=headers)
    assert detail.json()["scopes"] == ["finance:read"]
    await gateway.service._audit.close()
