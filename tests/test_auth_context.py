"""身份上下文：传输层注入，生产模式禁止显式令牌。"""

from __future__ import annotations

import pytest

from core.auth_context import auth_context, current_auth_token, resolve_auth_token
from core.errors import AuthenticationError


def test_auth_context_is_scoped():
    assert current_auth_token() is None
    with auth_context("token-test"):
        assert current_auth_token() == "token-test"
        assert resolve_auth_token() == "token-test"
    assert current_auth_token() is None


def test_missing_token_is_rejected():
    with pytest.raises(AuthenticationError, match="缺少身份令牌"):
        resolve_auth_token()


def test_production_rejects_explicit_token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_ENV", "production")
    with pytest.raises(AuthenticationError, match="禁止通过参数传递"):
        resolve_auth_token("token-test")
