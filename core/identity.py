"""身份解析：用户名密码本地 JWT、OIDC/JWKS 与开发静态令牌。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import jwt

from core.errors import AuthenticationError
from core.infra import env_keys

PBKDF2_ALGORITHM = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 200_000

SOURCE_PASSWORD = "password"
SOURCE_OIDC = "oidc"
SOURCE_DEVELOPMENT = "development"


@dataclass(frozen=True)
class Identity:
    subject: str
    tenant: str
    scopes: frozenset[str]
    source: str = SOURCE_PASSWORD
    on_behalf_of: "Identity | None" = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def with_scopes(self, scopes: frozenset[str]) -> "Identity":
        return Identity(
            subject=self.subject,
            tenant=self.tenant,
            scopes=scopes,
            source=self.source,
            on_behalf_of=self.on_behalf_of,
        )


class IdentityProvider(Protocol):
    def resolve(self, token: str) -> Identity: ...


@dataclass(frozen=True)
class PasswordUser:
    username: str
    tenant: str
    scopes: frozenset[str]
    password_hash: str


class JsonUserStore:
    """JSON 本地用户库；只保存 PBKDF2 摘要与盐，不保存明文密码。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def find(self, username: str) -> PasswordUser | None:
        with self._path.open(encoding="utf-8") as handle:
            data = json.load(handle)
        for record in data.get("users", []):
            if record.get("username") != username:
                continue
            return PasswordUser(
                username=str(record["username"]),
                tenant=str(record["tenant"]),
                scopes=frozenset(str(scope) for scope in record.get("scopes", [])),
                password_hash=str(record["password_hash"]),
            )
        return None


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return "{}${}${}${}".format(
        PBKDF2_ALGORITHM,
        iterations,
        base64.b64encode(salt).decode(),
        base64.b64encode(digest).decode(),
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, raw_iterations, raw_salt, raw_digest = encoded.split("$", 3)
        if algorithm != PBKDF2_ALGORITHM:
            return False
        salt = base64.b64decode(raw_salt)
        expected = base64.b64decode(raw_digest)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt, int(raw_iterations)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


class LocalTokenIssuer:
    """用户名密码登录后签发的短期平台 JWT，同时负责校验。"""

    def __init__(
        self,
        *,
        secret: str,
        issuer: str,
        audience: str,
        expires_in: int = 3600,
    ) -> None:
        if not secret:
            raise AuthenticationError("平台 JWT 密钥不能为空")
        self._secret = secret
        self._issuer = issuer
        self._audience = audience
        self._expires_in = expires_in

    @classmethod
    def from_env(cls) -> "LocalTokenIssuer":
        production = os.getenv(env_keys.ENV) == "production"
        secret = os.getenv(env_keys.PASSWORD_JWT_SECRET)
        if not secret:
            if production:
                raise AuthenticationError("生产环境必须配置 PLATFORM_PASSWORD_JWT_SECRET")
            secret = "dev-only-local-token-secret-0123456789"
        return cls(
            secret=secret,
            issuer=os.getenv(env_keys.LOCAL_TOKEN_ISSUER, "domain-platform"),
            audience=os.getenv(env_keys.LOCAL_TOKEN_AUDIENCE, "domain-platform-web"),
            expires_in=int(os.getenv(env_keys.LOCAL_TOKEN_TTL, "3600")),
        )

    def issue(self, identity: Identity, *, on_behalf_of: Identity | None = None) -> str:
        now = int(time.time())
        claims = {
            "sub": identity.subject,
            "tenant": identity.tenant,
            "scope": " ".join(sorted(identity.scopes)),
            "source": identity.source,
            "iss": self._issuer,
            "aud": self._audience,
            "iat": now,
            "exp": now + self._expires_in,
        }
        if on_behalf_of is not None:
            claims.update(
                {
                    "obo_sub": on_behalf_of.subject,
                    "obo_tenant": on_behalf_of.tenant,
                    "obo_scope": " ".join(sorted(on_behalf_of.scopes)),
                }
            )
        return jwt.encode(claims, self._secret, algorithm="HS256")

    def resolve(self, token: str) -> Identity:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["exp", "sub", "tenant"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError(f"平台 token 校验失败: {exc}") from exc
        raw_scopes = claims.get("scope", "")
        scopes = frozenset(str(raw_scopes).split()) if isinstance(raw_scopes, str) else frozenset()
        obo_sub = str(claims.get("obo_sub", "")).strip()
        obo_tenant = str(claims.get("obo_tenant", "")).strip()
        raw_obo_scopes = claims.get("obo_scope", "")
        obo_scopes = (
            frozenset(str(raw_obo_scopes).split())
            if isinstance(raw_obo_scopes, str) else frozenset()
        )
        on_behalf_of = (
            Identity(subject=obo_sub, tenant=obo_tenant, scopes=obo_scopes)
            if obo_sub and obo_tenant else None
        )
        return Identity(
            subject=str(claims["sub"]),
            tenant=str(claims["tenant"]),
            scopes=scopes,
            source=str(claims.get("source", SOURCE_PASSWORD)),
            on_behalf_of=on_behalf_of,
        )


class PasswordAuthService:
    """校验用户名密码并签发平台 token。"""

    def __init__(self, store: JsonUserStore, issuer: LocalTokenIssuer) -> None:
        self._store = store
        self._issuer = issuer

    @classmethod
    def from_env(cls) -> "PasswordAuthService":
        store_path = os.getenv(env_keys.USER_STORE, "config/users.json")
        if os.getenv(env_keys.ENV) == "production" and store_path == "config/users.json":
            raise AuthenticationError(
                "生产环境必须配置 PLATFORM_USER_STORE 指向外部用户库"
            )
        return cls(JsonUserStore(store_path), LocalTokenIssuer.from_env())

    def tenant_for(self, username: str) -> str | None:
        """读取用户所属租户，供登录审计使用；不存在返回 None。"""
        user = self._store.find(username)
        return user.tenant if user else None

    def authenticate(self, username: str, password: str) -> str:
        user = self._store.find(username)
        if user is None or not verify_password(password, user.password_hash):
            raise AuthenticationError("用户名或密码错误")
        return self._issuer.issue(
            Identity(subject=user.username, tenant=user.tenant, scopes=user.scopes)
        )


class StaticIdentityProvider:
    """开发环境内存 token → 身份映射；生产环境禁止使用。"""

    def __init__(self, tokens: dict[str, Identity]) -> None:
        if not tokens:
            raise ValueError("至少需要配置一个身份令牌")
        self._tokens = dict(tokens)

    def resolve(self, token: str) -> Identity:
        identity = self._tokens.get(token)
        if identity is None:
            raise AuthenticationError("身份令牌无效或已撤销")
        return identity


@dataclass(frozen=True)
class OidcIdentityProvider:
    """校验 OIDC access token，并将标准/自定义 claim 映射为平台身份。"""

    issuer: str
    audience: str
    jwks_url: str | None = None
    client_secret: str | None = None
    algorithms: tuple[str, ...] = ("RS256",)
    scope_claim: str = "scope"
    tenant_claim: str = "tenant"
    default_tenant: str | None = None
    leeway: int = 30

    @classmethod
    def from_env(cls) -> "OidcIdentityProvider":
        algorithms = tuple(
            item.strip()
            for item in os.getenv(env_keys.OIDC_ALGORITHMS, "RS256").split(",")
            if item.strip()
        )
        return cls(
            issuer=os.environ[env_keys.OIDC_ISSUER],
            audience=os.environ[env_keys.OIDC_AUDIENCE],
            jwks_url=os.getenv(env_keys.OIDC_JWKS_URL),
            client_secret=os.getenv(env_keys.OIDC_CLIENT_SECRET),
            algorithms=algorithms,
            scope_claim=os.getenv(env_keys.OIDC_SCOPE_CLAIM, "scope"),
            tenant_claim=os.getenv(env_keys.OIDC_TENANT_CLAIM, "tenant"),
            default_tenant=os.getenv(env_keys.OIDC_DEFAULT_TENANT) or None,
        )

    def _candidate_keys(
        self, token: str, header: dict[str, object], algorithm: str
    ) -> list[str | object]:
        if algorithm.startswith("HS") and self.client_secret:
            return [self.client_secret]
        if not self.jwks_url:
            raise AuthenticationError("OIDC 缺少 JWKS 或共享密钥配置")
        client = jwt.PyJWKClient(self.jwks_url)
        try:
            if header.get("kid"):
                return [client.get_signing_key_from_jwt(token).key]
            keys = client.get_signing_keys()
        except jwt.PyJWTError as exc:
            raise AuthenticationError(f"OIDC token 校验失败: {exc}") from exc
        candidates = [
            key.key
            for key in keys
            if key.algorithm_name == algorithm
            and key.public_key_use in (None, "sig")
        ]
        if not candidates:
            raise AuthenticationError("OIDC token 校验失败: JWKS 中没有可用签名密钥")
        return candidates

    def resolve(self, token: str) -> Identity:
        try:
            header = jwt.get_unverified_header(token)
            algorithm = str(header.get("alg", ""))
            if algorithm not in self.algorithms:
                raise AuthenticationError(f"不支持的 JWT 算法: {algorithm}")

            claims: dict[str, object] | None = None
            last_error: jwt.PyJWTError | None = None
            for key in self._candidate_keys(token, header, algorithm):
                try:
                    claims = jwt.decode(
                        token,
                        key,
                        algorithms=[algorithm],
                        audience=self.audience,
                        issuer=self.issuer,
                        leeway=self.leeway,
                        options={"require": ["exp", "sub"]},
                    )
                    break
                except jwt.PyJWTError as exc:
                    last_error = exc
            if claims is None:
                raise AuthenticationError(f"OIDC token 校验失败: {last_error}")
        except AuthenticationError:
            raise
        except jwt.PyJWTError as exc:
            raise AuthenticationError(f"OIDC token 校验失败: {exc}") from exc

        subject = str(claims.get("sub", "")).strip()
        tenant = str(
            claims.get(self.tenant_claim, "")
            or claims.get("tid", "")
            or self.default_tenant
            or ""
        ).strip()
        if not subject or not tenant:
            raise AuthenticationError("OIDC token 缺少 sub 或 tenant claim")

        raw_scopes = claims.get(self.scope_claim, claims.get("scopes", []))
        if isinstance(raw_scopes, str):
            scopes = frozenset(raw_scopes.split())
        elif isinstance(raw_scopes, list):
            scopes = frozenset(str(scope) for scope in raw_scopes)
        else:
            scopes = frozenset()
        obo_sub = str(claims.get("obo_sub", "")).strip()
        obo_tenant = str(claims.get("obo_tenant", "")).strip()
        raw_obo_scopes = claims.get("obo_scope", "")
        if isinstance(raw_obo_scopes, str):
            obo_scopes = frozenset(raw_obo_scopes.split())
        elif isinstance(raw_obo_scopes, list):
            obo_scopes = frozenset(str(scope) for scope in raw_obo_scopes)
        else:
            obo_scopes = frozenset()
        on_behalf_of = (
            Identity(subject=obo_sub, tenant=obo_tenant, scopes=obo_scopes)
            if obo_sub and obo_tenant else None
        )
        return Identity(
            subject=subject, tenant=tenant, scopes=scopes, source=SOURCE_OIDC,
            on_behalf_of=on_behalf_of,
        )


class CompositeIdentityProvider:
    """按 OIDC → 本地 JWT → 开发静态令牌顺序解析，统一为平台 Identity。"""

    def __init__(self, providers: list[IdentityProvider]) -> None:
        self._providers = providers

    def resolve(self, token: str) -> Identity:
        for provider in self._providers:
            try:
                return provider.resolve(token)
            except AuthenticationError:
                continue
        raise AuthenticationError("身份令牌无效或已撤销")


def development_identity_provider() -> StaticIdentityProvider:
    """开发/评测身份；生产环境必须由 identity_provider_from_env 拒绝。"""

    def dev_identity(subject: str, tenant: str, scopes: set[str]) -> Identity:
        return Identity(
            subject=subject,
            tenant=tenant,
            scopes=frozenset(scopes),
            source=SOURCE_DEVELOPMENT,
        )

    return StaticIdentityProvider(
        {
            "token-sales-read": dev_identity(
                "agent-sales", "acme", {"sales:read", "timeseries:read"}
            ),
            "token-no-scope": dev_identity("agent-restricted", "acme", {"profile:read"}),
            "token-beta": dev_identity("agent-beta", "beta", {"sales:read"}),
            "token-all-scopes": dev_identity(
                "agent-eval",
                "acme",
                {"sales:read", "timeseries:read", "video:read", "cua:read"},
            ),
            "token-admin": dev_identity("admin", "acme", {"admin:read", "admin:write"}),
            "token-owner": dev_identity("owner", "acme", {"admin:read", "admin:write"}),
        }
    )


def identity_provider_from_env() -> IdentityProvider:
    """按环境组合身份实现；生产未配置 OIDC 时 fail-closed。"""
    production = os.getenv(env_keys.ENV) == "production"
    issuer = os.getenv(env_keys.OIDC_ISSUER)
    audience = os.getenv(env_keys.OIDC_AUDIENCE)
    if production and not (issuer and audience):
        raise AuthenticationError(
            "生产环境必须配置 PLATFORM_OIDC_ISSUER 与 PLATFORM_OIDC_AUDIENCE"
        )
    providers: list[IdentityProvider] = []
    if issuer and audience:
        providers.append(OidcIdentityProvider.from_env())
    providers.append(LocalTokenIssuer.from_env())
    if not production:
        providers.append(development_identity_provider())
    return CompositeIdentityProvider(providers)