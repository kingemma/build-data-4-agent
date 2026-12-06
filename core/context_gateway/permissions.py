"""权限网关。只读不等于权限边界；scope 决定视图，tenant 强制隔离。"""

from __future__ import annotations

from dataclasses import dataclass

from core.contract_validation import load_tool_whitelist
from core.errors import PermissionDeniedError
from core.identity import Identity, IdentityProvider
from core.models import UnifiedEvent


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    required_scopes: frozenset[str]


class PermissionGateway:
    def __init__(self, identity_provider: IdentityProvider) -> None:
        self._identity_provider = identity_provider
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
