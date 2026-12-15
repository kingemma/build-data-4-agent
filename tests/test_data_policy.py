"""运行时行/列策略与 OBO：数据级授权必须跟随身份即时生效。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from core.context_gateway import bootstrap_gateway
from core.context_gateway.permissions import PermissionGateway
from core.errors import PermissionDeniedError
from core.governance.data_policy import DataPolicyStore
from core.identity import Identity, LocalTokenIssuer


def _identity(scopes: set[str], tenant: str = "acme") -> Identity:
    return Identity(subject="agent", tenant=tenant, scopes=frozenset(scopes))


def _identity_provider(identity: Identity):
    from core.identity import StaticIdentityProvider

    return StaticIdentityProvider({"t": identity})


def test_row_policy_filters_payload_and_column_policy_denies_or_masks(tmp_path: Path):
    from core.catalog import AssetCatalog, AssetKind, AssetRecord, Namespace

    catalog = AssetCatalog(tmp_path / "catalog.json")
    catalog.register(
        AssetRecord(
            namespace=Namespace.parse("analytics.sales.orders"),
            kind=AssetKind.TABLE,
            owner="data-team",
        ),
        tenant="acme",
    )
    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    store.replace(
        {
            "sales:read": {
                "rows": [{"field": "region", "allowed_values": ["华东区"]}],
                "columns": {
                    "analytics.sales.orders": {
                        "deny": ["amount"],
                        "mask": ["customer_email"],
                    }
                },
            }
        }
    )
    permissions = PermissionGateway(
        _identity_provider(_identity({"sales:read"})),
        data_policy_store=store,
        asset_catalog=catalog,
    )
    identity = permissions.resolve("t")

    assert permissions.can_read_payload(identity, {"region": "华东区"}) is True
    assert permissions.can_read_payload(identity, {"region": "北美区"}) is False
    assert permissions.can_read_payload(identity, {}) is False
    assert permissions.can_read_column(identity, "analytics.sales.orders", "order_id") is True
    assert permissions.can_read_column(identity, "analytics.sales.orders", "amount") is False
    masked = permissions.mask_payload(
        identity, "analytics.sales.orders", {"customer_email": "a@example.com", "order_id": "o-1"}
    )
    assert masked == {"customer_email": "***", "order_id": "o-1"}


def test_data_policy_rejects_malformed_rules(tmp_path: Path):
    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    with pytest.raises(ValidationError):
        store.replace({"sales:read": {"rows": [{"field": "region", "allowed_values": []}]}})


def test_obo_token_intersects_actor_and_subject_scopes():
    issuer = LocalTokenIssuer(secret="s" * 32, issuer="platform", audience="agent")
    actor = _identity({"sales:read", "admin:write"})
    subject = Identity(subject="user", tenant="acme", scopes=frozenset({"sales:read", "video:read"}))
    token = issuer.issue(actor, on_behalf_of=subject)

    permissions = PermissionGateway(issuer)
    identity = permissions.resolve(token)

    assert identity.subject == "agent"
    assert identity.on_behalf_of.subject == "user"
    assert identity.scopes == frozenset({"sales:read"})


def test_obo_token_rejects_cross_tenant_subject():
    issuer = LocalTokenIssuer(secret="s" * 32, issuer="platform", audience="agent")
    actor = _identity({"sales:read"})
    subject = Identity(subject="user", tenant="beta", scopes=frozenset({"sales:read"}))
    token = issuer.issue(actor, on_behalf_of=subject)

    permissions = PermissionGateway(issuer)
    with pytest.raises(PermissionDeniedError):
        permissions.resolve(token)


async def test_row_policy_filters_facts_to_allowed_rows(gateway, tmp_path: Path):
    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    store.replace(
        {"sales:read": {"rows": [{"field": "region", "allowed_values": ["华东区"]}]}}
    )
    gateway.service._permissions._data_policy_store = store

    result = await gateway.service.search_context("订单金额", "token-sales-read")
    fact = next(item for item in result["facts"] if item["metric_urn"] == "urn:metric:order_amount:v1")

    assert fact["value"] == 21800.0
    assert len(fact["provenance"]) == 2


async def test_column_policy_blocks_fact_and_audits_deny(gateway, tmp_path: Path):
    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    store.replace(
        {
            "sales:read": {
                "columns": {"analytics.sales.orders": {"deny": ["amount"]}}
            }
        }
    )
    gateway.service._permissions._data_policy_store = store

    result = await gateway.service.search_context("订单金额", "token-sales-read")
    assert result["facts"] == []

    rows = await gateway.service._audit.query(tenant="acme")
    assert any(
        row["decision"] == "deny" and "列策略" in row["reason"] for row in rows
    )
