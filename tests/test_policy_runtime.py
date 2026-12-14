"""策略接入运行时鉴权：PolicyStore 的 scope→可见视图即时影响网关。"""

from __future__ import annotations

from pathlib import Path

import yaml

from core.context_gateway.permissions import PermissionGateway
from core.governance.policy_store import PolicyStore
from core.identity import Identity, StaticIdentityProvider


def _gateway_with_policy(policy_path: Path) -> PermissionGateway:
    provider = StaticIdentityProvider(
        {
            "t": Identity(
                subject="u", tenant="acme", scopes=frozenset({"sales:read"})
            )
        }
    )
    return PermissionGateway(provider, policy_store=PolicyStore(policy_path))


def test_policy_controls_visible_views_and_reloads_live(tmp_path: Path):
    policy_path = tmp_path / "policies.yaml"
    policy_path.write_text(
        yaml.safe_dump(
            {"version": "1.0.0", "policies": {"sales:read": ["urn:metric:order_count:v1"]}},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    gateway = _gateway_with_policy(policy_path)
    identity = gateway.resolve("t")

    assert gateway.can_read_view(identity, "urn:metric:order_count:v1") is True
    assert gateway.can_read_view(identity, "urn:metric:order_amount:v1") is False

    # 模拟前端 PATCH：外部进程改写同一策略文件，网关下次读取即时生效。
    policy_path.write_text(
        yaml.safe_dump(
            {
                "version": "1.0.0",
                "policies": {
                    "sales:read": [
                        "urn:metric:order_count:v1", "urn:metric:order_amount:v1"
                    ]
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    assert gateway.can_read_view(identity, "urn:metric:order_amount:v1") is True


def test_wildcard_view_grants_all():
    provider = StaticIdentityProvider(
        {"t": Identity(subject="u", tenant="acme", scopes=frozenset({"sales:read"}))}
    )
    # 无策略文件时 DEFAULT_POLICIES 不含 admin:*，显式给一个含 * 的 store 由测试注入
    gateway = PermissionGateway(provider, policy_store=PolicyStoreWildcardStub())
    identity = gateway.resolve("t")
    assert gateway.can_read_view(identity, "urn:metric:any:v9") is True


class PolicyStoreWildcardStub:
    def load(self) -> dict[str, list[str]]:
        return {"sales:read": ["*"]}

async def test_policy_filters_facts_and_audits_deny(gateway, tmp_path):
    """策略限制可见 metric 后，search_context 过滤掉无权限 fact，并写审计。"""
    from core.governance.policy_store import PolicyStore

    policy_path = tmp_path / "policies.yaml"
    policy_path.write_text(
        yaml.safe_dump(
            {
                "version": "1.0.0",
                "policies": {
                    "sales:read": ["urn:metric:device_online_rate:v1"],
                    "timeseries:read": ["urn:metric:device_online_rate:v1"],
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    gateway.service._permissions._policy_store = PolicyStore(policy_path)

    result = await gateway.service.search_context("订单金额", "token-sales-read")
    assert result["facts"] == []

    rows = await gateway.service._audit.query(tenant="acme")
    policy_denies = [
        row for row in rows if "视图" in row["reason"] and row["decision"] == "deny"
    ]
    assert policy_denies
