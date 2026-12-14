"""统一资产目录：四类资产、三级命名空间、owner/schema/tags、ACL 继承。"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.catalog.models import AssetKind, AssetRecord, Namespace
from core.catalog.store import AssetCatalog


def _asset(ns: str, kind: AssetKind = AssetKind.TABLE, **kwargs) -> AssetRecord:
    return AssetRecord(
        namespace=Namespace.parse(ns),
        kind=kind,
        owner="data-team",
        fields={"order_id": "string", "amount": "number"},
        tags=kwargs.pop("tags", []),
        scopes=kwargs.pop("scopes", ["sales:read"]),
        **kwargs,
    )


def test_four_asset_kinds_and_three_level_namespace():
    ns = Namespace.parse("analytics.sales.orders")
    assert ns.catalog == "analytics"
    assert ns.schema == "sales"
    assert ns.asset == "orders"
    assert str(ns) == "analytics.sales.orders"
    assert {kind.value for kind in AssetKind} == {"table", "volume", "model", "external"}


def test_catalog_registers_and_lists_by_tenant(tmp_path: Path):
    catalog = AssetCatalog(tmp_path / "catalog.json")
    catalog.register(_asset("analytics.sales.orders"), tenant="acme")
    catalog.register(_asset("analytics.sales.frames", AssetKind.VOLUME), tenant="acme")
    catalog.register(_asset("analytics.sales.orders"), tenant="beta")

    assert len(catalog.list(tenant="acme")) == 2
    assert len(catalog.list(tenant="beta")) == 1
    assert catalog.get("analytics.sales.orders", tenant="acme") is not None
    assert catalog.get("analytics.sales.orders", tenant="beta") is not None


def test_acl_inherits_catalog_to_schema_to_asset(tmp_path: Path):
    catalog = AssetCatalog(tmp_path / "catalog.json")
    catalog.set_scopes("analytics", tenant="acme", scopes=["sales:read"])
    catalog.set_scopes("analytics.sales", tenant="acme", scopes=["finance:read"])

    asset = _asset("analytics.sales.orders")  # 自身 scopes=sales:read
    catalog.register(asset, tenant="acme")
    effective = catalog.effective_scopes("analytics.sales.orders", tenant="acme")
    # 资产级 scopes 优先；未指定的 schema/catalog 逐层回退
    assert effective == {"sales:read"}

    no_scopes = _asset("analytics.sales.metrics", scopes=[])
    catalog.register(no_scopes, tenant="acme")
    assert catalog.effective_scopes("analytics.sales.metrics", tenant="acme") == {"finance:read"}

    bare = _asset("analytics.other.events", scopes=[])
    catalog.register(bare, tenant="acme")
    assert catalog.effective_scopes("analytics.other.events", tenant="acme") == {"sales:read"}


def test_external_asset_is_mirror_without_etl(tmp_path: Path):
    catalog = AssetCatalog(tmp_path / "catalog.json")
    external = _asset("ext.crm.orders", AssetKind.EXTERNAL, source_ref="mysql://crm/orders")
    catalog.register(external, tenant="acme")
    stored = catalog.get("ext.crm.orders", tenant="acme")
    assert stored.kind == AssetKind.EXTERNAL
    assert stored.source_ref == "mysql://crm/orders"
