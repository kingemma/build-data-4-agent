"""OIDC 身份提供者：离线 HS256 验证与失败路径。"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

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


def _serve_jwks(payload: dict[str, object]) -> tuple[ThreadingHTTPServer, str]:
    body = json.dumps(payload).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/.well-known/jwks.json"


def test_oidc_from_env_reads_default_tenant(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("PLATFORM_OIDC_AUDIENCE", "domain-platform")
    monkeypatch.setenv("PLATFORM_OIDC_DEFAULT_TENANT", "acme")
    provider = OidcIdentityProvider.from_env()
    assert provider.default_tenant == "acme"


def test_oidc_jwks_token_without_kid_and_default_tenant():
    """兼容 LoginOne：JWT header 无 kid、access_token 无 tenant claim。"""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": "loginone-key", "alg": "RS256", "use": "sig"})
    server, jwks_url = _serve_jwks({"keys": [jwk]})
    try:
        now = int(time.time())
        token = jwt.encode(
            {
                "sub": "one-id-123",
                "scope": "openid profile admin:read",
                "iss": "https://issuer.example.com",
                "aud": "domain-platform",
                "iat": now,
                "exp": now + 300,
            },
            private_key,
            algorithm="RS256",
        )
        assert "kid" not in jwt.get_unverified_header(token)
        provider = OidcIdentityProvider(
            issuer="https://issuer.example.com",
            audience="domain-platform",
            jwks_url=jwks_url,
            algorithms=("RS256",),
            tenant_claim="tenant",
            default_tenant="acme",
        )
        identity = provider.resolve(token)
        assert identity.subject == "one-id-123"
        assert identity.tenant == "acme"
        assert identity.scopes == frozenset({"openid", "profile", "admin:read"})
        assert identity.source == "oidc"
    finally:
        server.shutdown()
        server.server_close()
