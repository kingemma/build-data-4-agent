"""权限网关：越权必拒、tenant 隔离、白名单、不可伪造 scope。"""

from __future__ import annotations

import pytest

from core.errors import AuthenticationError, PermissionDeniedError


async def test_missing_scope_is_denied_and_audited(gateway):
    with pytest.raises(PermissionDeniedError, match="sales:read"):
        await gateway.service.search_context("订单", "token-no-scope")

    rows = await gateway.service._audit.query()
    denied = [row for row in rows if row["decision"] == "deny"]
    assert len(denied) == 1
    assert denied[0]["tool"] == "search_context"
    assert denied[0]["subject"] == "agent-restricted"
    assert "sales:read" in denied[0]["reason"]


async def test_invalid_token_is_denied_and_audited(gateway):
    with pytest.raises(AuthenticationError):
        await gateway.service.search_context("订单", "forged-token")

    rows = await gateway.service._audit.query()
    assert rows[-1]["decision"] == "deny"
    assert rows[-1]["subject"] == "anonymous"


async def test_tenant_isolation(gateway):
    acme = await gateway.service.search_context("订单", "token-sales-read")
    beta = await gateway.service.search_context("订单", "token-beta")

    assert acme["facts"] and beta["facts"]
    acme_events = {fact["provenance"][0] for fact in acme["facts"]}
    beta_events = {fact["provenance"][0] for fact in beta["facts"]}
    assert acme_events.isdisjoint(beta_events)
    assert all(fact["provenance"][0] == "01JQ0000000000000000000004" for fact in beta["facts"])


def test_whitelist_excludes_generic_execution_tools(gateway):
    names = gateway.service._permissions.tool_names
    assert len(names) == 7
    assert "execute_sql" not in names
    assert "run_shell" not in names
    assert "http_request" not in names
    assert "register_tool" not in names


async def test_video_and_cua_tools_require_scope(gateway):
    with pytest.raises(PermissionDeniedError, match="video:read"):
        await gateway.service.describe_video("camera-1", "token-sales-read")
    with pytest.raises(PermissionDeniedError, match="cua:read"):
        await gateway.service.replay_trajectory("trace-m2-001", "token-sales-read")
