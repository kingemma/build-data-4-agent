"""OIDC 身份提供者：离线 HS256 验证与失败路径。"""

from __future__ import annotations

import time

import jwt
import pytest

from core.errors import AuthenticationError
from core.identity import OidcIdentityProvider

SECRET = "0123456789abcdef0123456789abcdef"


def make_token(**overrides: object) -> str:
    now = int(time.time())
    claims: dict[str, object] = {
        "sub": "oidc-user",
        "tenant": "acme",
        "scope": "sales:read timeseries:read",
        "iss": "https://issuer.example.com",
        "aud": "domain-platform",
        "iat": now,
        "exp": now + 300,
    }
    claims.update(overrides)
    return jwt.encode(claims, SECRET, algorithm="HS256")


@pytest.fixture
def provider() -> OidcIdentityProvider:
    return OidcIdentityProvider(
        issuer="https://issuer.example.com",
        audience="domain-platform",
        client_secret=SECRET,
        algorithms=("HS256",),
        scope_claim="scope",
        tenant_claim="tenant",
    )


def test_oidc_token_maps_to_identity(provider: OidcIdentityProvider):
    identity = provider.resolve(make_token())
    assert identity.subject == "oidc-user"
    assert identity.tenant == "acme"
    assert identity.scopes == frozenset({"sales:read", "timeseries:read"})
    assert identity.source == "oidc"


def test_oidc_rejects_expired_token(provider: OidcIdentityProvider):
    token = make_token(exp=int(time.time()) - 60)
    with pytest.raises(AuthenticationError, match="校验失败"):
        provider.resolve(token)


def test_oidc_rejects_wrong_audience(provider: OidcIdentityProvider):
    token = make_token(aud="another-audience")
    with pytest.raises(AuthenticationError, match="校验失败"):
        provider.resolve(token)


def test_oidc_rejects_token_without_tenant(provider: OidcIdentityProvider):
    token = make_token(tenant=None)
    with pytest.raises(AuthenticationError, match="缺少 sub 或 tenant"):
        provider.resolve(token)
