"""权限网关。只读不等于权限边界；scope 决定视图，tenant 强制隔离。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.contract_validation import load_tool_whitelist
from core.errors import PermissionDeniedError
from core.governance.data_policy import DataPolicyStore
from core.identity import Identity, IdentityProvider
from core.models import UnifiedEvent


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    required_scopes: frozenset[str]


class PermissionGateway:
    def __init__(
        self,
        identity_provider: IdentityProvider,
        policy_store: Any | None = None,
        data_policy_store: Any | None = None,
    ) -> None:
        self._identity_provider = identity_provider
        if policy_store is None:
            from core.governance.policy_store import PolicyStore

            policy_store = PolicyStore()
        self._policy_store = policy_store
        self._data_policy_store = data_policy_store or DataPolicyStore()
        whitelist = load_tool_whitelist()
        forbidden = set(whitelist.get("forbidden_tools", []))
        self._policies: dict[str, ToolPolicy] = {}
        for tool in whitelist["tools"]:
            name = tool["name"]
            if name in forbidden:
                raise ValueError(f"白名单工具与禁用的工具冲突: {name}")
            self._policies[name] = ToolPolicy(
                name=name,
                required_scopes=frozenset(tool.get("required_scopes", [])),
            )

    @property
    def tool_names(self) -> frozenset[str]:
        return frozenset(self._policies)

    def resolve(self, token: str) -> Identity:
        identity = self._identity_provider.resolve(token)
        if not identity.tenant:
            raise PermissionDeniedError("身份缺少 tenant，拒绝调用")
        if identity.on_behalf_of is not None:
            delegate = identity.on_behalf_of
            if delegate.tenant != identity.tenant:
                raise PermissionDeniedError("OBO 被代理人 tenant 与调用方不一致")
            identity = identity.with_scopes(identity.scopes & delegate.scopes)
        return identity

    def authorize(self, token: str, tool_name: str) -> Identity:
        identity = self.resolve(token)
        self.authorize_identity(identity, tool_name)
        return identity

    def authorize_identity(self, identity: Identity, tool_name: str) -> None:
        policy = self._policies.get(tool_name)
        if policy is None:
            raise PermissionDeniedError(
                f"工具 {tool_name} 不在白名单中，拒绝调用",
                required_scope=None,
            )
        missing = sorted(policy.required_scopes - identity.scopes)
        if missing:
            raise PermissionDeniedError(
                f"身份 {identity.subject} 缺少 scope: {', '.join(missing)}",
                required_scope=missing[0],
            )

    def can_read_event(self, identity: Identity, event: UnifiedEvent) -> bool:
        """数据级 ACL：tenant 必须一致，且数据的 scopes 必须全部被身份覆盖。"""
        if event.acl.tenant != identity.tenant:
            return False
        return all(scope in identity.scopes for scope in event.acl.scopes)

    def can_read_view(self, identity: Identity, metric_urn: str) -> bool:
        """语义视图级 ACL：metric_urn 必须落在身份某一 scope 的可见视图内。

        策略文件每次读取，Admin PATCH 后即时生效；`*` 表示该 scope 可见全部视图。
        """
        policies = self._policy_store.load()
        for scope in identity.scopes:
            views = policies.get(scope, [])
            if "*" in views or metric_urn in views:
                return True
        return False

    def _scope_policies(self, identity: Identity) -> list[Any]:
        policies = self._data_policy_store.load()
        return [policies[scope] for scope in identity.scopes if scope in policies]

    def can_read_payload(self, identity: Identity, payload: dict[str, Any] | None) -> bool:
        """行级 ACL：任一适用规则不满足即拒绝；无法读取 payload 时 fail-closed。"""
        applicable = self._scope_policies(identity)
        if not applicable:
            return True
        if payload is None:
            return False
        for policy in applicable:
            for rule in policy.rows:
                if payload.get(rule.field) not in rule.allowed_values:
                    return False
        return True

    def can_read_column(self, identity: Identity, asset_ref: str | None, column: str) -> bool:
        """列级 ACL：任一适用 scope 显式拒绝该列即拒绝。"""
        if not asset_ref:
            return True
        for policy in self._scope_policies(identity):
            rule = policy.columns.get(asset_ref)
            if rule is not None and column in rule.deny:
                return False
        return True

    def can_read_mappings(self, identity: Identity, mappings: list[Any]) -> bool:
        return all(
            self.can_read_column(identity, getattr(mapping, "asset_ref", None), mapping.source_field)
            for mapping in mappings
        )

    def mask_payload(
        self, identity: Identity, asset_ref: str | None, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """列级脱敏：对适用 scope 的 mask 列统一替换为固定占位符。"""
        masked = dict(payload)
        if not asset_ref:
            return masked
        for policy in self._scope_policies(identity):
            rule = policy.columns.get(asset_ref)
            if rule is None:
                continue
            for column in rule.mask:
                if column in masked:
                    masked[column] = "***"
        return masked
