"""FastAPI /api/v1。前端不得直连 MCP Gateway、数据库或对象存储。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import ValidationError

from core.auth_context import auth_context
from core.catalog import AssetCatalog, AssetRecord, Namespace
from core.context_gateway.server import ContextGateway
from core.errors import AuthenticationError, ContractViolationError, PlatformError
from core.governance.data_policy import DataPolicyStore
from core.governance.evaluation_metrics import MetricsRegistry
from core.governance.identity_registry import IdentityRegistry
from core.governance.login_security import LoginSecurity
from core.governance.policy_store import PolicyStore
from core.identity import PasswordAuthService
from core.infra import env_keys


def create_admin_app(gateway: ContextGateway | None = None) -> FastAPI:
    if gateway is None:
        import asyncio

        from core.context_gateway.server import create_gateway

        gateway = create_gateway()
        asyncio.run(gateway.service.initialize())

    app = FastAPI(title="Domain Data Platform Admin API", version="1.0.0")
    service = gateway.service
    permissions = service._permissions
    metrics: MetricsRegistry = service._metrics
    password_auth = PasswordAuthService.from_env()
    login_security = LoginSecurity(service._audit)
    app.state.login_security = login_security
    sources: list[dict[str, Any]] = [
        {"id": "airbyte:salesforce:orders", "tenant": "acme", "type": "business_system", "health": "ok"},
        {"id": "videopipe:rtsp:camera-1", "tenant": "acme", "type": "video", "health": "ok"},
    ]
    policy_store = PolicyStore()
    app.state.policy_store = policy_store
    data_policy_store = DataPolicyStore()
    app.state.data_policy_store = data_policy_store
    identity_registry = IdentityRegistry()
    app.state.identity_registry = identity_registry
    data_dir = os.getenv(env_keys.DATA_DIR)
    catalog_path = (
        Path(data_dir) / "asset_catalog.json"
        if data_dir
        else Path(tempfile.gettempdir()) / "build-data-4-agent" / "asset_catalog.json"
    )
    asset_catalog = AssetCatalog(catalog_path)
    app.state.asset_catalog = asset_catalog

    def require(scope: str):
        async def dependency(
            authorization: str | None = Header(default=None),
            x_auth_token: str | None = Header(default=None),
        ) -> str:
            token = None
            if authorization and authorization.lower().startswith("bearer "):
                token = authorization.split(" ", 1)[1].strip()
            elif x_auth_token:
                token = x_auth_token
            if not token:
                raise HTTPException(status_code=401, detail="缺少身份令牌")
            if identity_registry.is_revoked(token):
                raise HTTPException(status_code=401, detail="身份令牌已撤销")
            with auth_context(token):
                try:
                    identity = permissions.authorize(token, "list_capabilities")
                except PlatformError as exc:
                    raise HTTPException(status_code=403, detail=exc.message) from exc
                if scope not in identity.scopes:
                    raise HTTPException(status_code=403, detail=f"缺少 scope: {scope}")
                yield identity.tenant
        return dependency

    @app.post("/api/v1/auth/password")
    async def password_login(payload: dict[str, Any]):
        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            raise HTTPException(status_code=400, detail="username 和 password 必填")
        locked_until = login_security.locked_until(username)
        if locked_until is not None:
            raise HTTPException(
                status_code=429,
                detail=f"账号已锁定，请在 {locked_until.isoformat()} 后重试",
            )
        try:
            token = password_auth.authenticate(username, password)
        except AuthenticationError as exc:
            await login_security.record_failure(username, exc.message)
            raise HTTPException(status_code=401, detail="用户名或密码错误") from exc
        tenant = password_auth.tenant_for(username)
        await login_security.record_success(username, tenant or "-")
        return {"access_token": token, "token_type": "Bearer", "expires_in": 3600}

    def asset_response(asset: AssetRecord) -> dict[str, Any]:
        return {
            "full_name": asset.full_name,
            "namespace": str(asset.namespace),
            "kind": asset.kind.value,
            "owner": asset.owner,
            "fields": dict(asset.fields),
            "tags": list(asset.tags),
            "scopes": list(asset.scopes),
            "source_ref": asset.source_ref,
        }

    @app.post("/api/v1/assets", status_code=201)
    async def create_asset(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        try:
            asset = AssetRecord(
                namespace=Namespace.parse(payload.get("namespace", "")),
                kind=payload.get("kind"),
                owner=payload.get("owner"),
                fields=payload.get("fields", {}),
                tags=payload.get("tags", []),
                scopes=payload.get("scopes", []),
                source_ref=payload.get("source_ref", ""),
            )
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if asset_catalog.get(asset.full_name, tenant=tenant) is not None:
            raise HTTPException(status_code=409, detail="资产已存在")
        asset_catalog.register(asset, tenant=tenant)
        return asset_response(asset)

    @app.get("/api/v1/assets")
    async def list_assets(tenant: str = Depends(require("admin:read"))):
        return [asset_response(asset) for asset in asset_catalog.list(tenant=tenant)]

    @app.get("/api/v1/assets/{full_name}")
    async def get_asset(
        full_name: str, tenant: str = Depends(require("admin:read"))
    ):
        asset = asset_catalog.get(full_name, tenant=tenant)
        if asset is None:
            raise HTTPException(status_code=404, detail="资产不存在")
        return asset_response(asset)

    @app.get("/api/v1/sources")
    async def list_sources(tenant: str = Depends(require("admin:read"))):
        return [item for item in sources if item["tenant"] == tenant]

    @app.post("/api/v1/sources", status_code=201)
    async def create_source(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        source_id = str(payload.get("id", "")).strip()
        if not source_id:
            raise HTTPException(status_code=400, detail="数据源 id 必填")
        if any(item["id"] == source_id and item["tenant"] == tenant for item in sources):
            raise HTTPException(status_code=409, detail="数据源已存在")
        record = {
            "id": source_id,
            "tenant": tenant,
            "type": str(payload.get("type", "business_system")),
            "health": str(payload.get("health", "unknown")),
        }
        sources.append(record)
        return record

    @app.patch("/api/v1/sources/{source_id}")
    async def update_source(
        source_id: str,
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:write")),
    ):
        record = next(
            (item for item in sources if item["id"] == source_id and item["tenant"] == tenant),
            None,
        )
        if record is None:
            raise HTTPException(status_code=404, detail="数据源不存在")
        for field in ("type", "health"):
            if field in payload:
                record[field] = str(payload[field])
        return record

    @app.delete("/api/v1/sources/{source_id}", status_code=204)
    async def delete_source(
        source_id: str, tenant: str = Depends(require("admin:write"))
    ):
        record = next(
            (item for item in sources if item["id"] == source_id and item["tenant"] == tenant),
            None,
        )
        if record is None:
            raise HTTPException(status_code=404, detail="数据源不存在")
        sources.remove(record)

    @app.post("/api/v1/sources/{source_id}/reconnect")
    async def reconnect_source(
        source_id: str, tenant: str = Depends(require("admin:write"))
    ):
        record = next(
            (item for item in sources if item["id"] == source_id and item["tenant"] == tenant),
            None,
        )
        if record is None:
            raise HTTPException(status_code=404, detail="数据源不存在")
        snapshot = service._health.snapshot(source_id)
        record["health"] = "ok" if snapshot and snapshot["health"] == "ok" else "unknown"
        return record

    @app.get("/api/v1/sources/{source_id}/health")
    async def source_health(
        source_id: str, tenant: str = Depends(require("admin:read"))
    ):
        if not any(item["id"] == source_id and item["tenant"] == tenant for item in sources):
            raise HTTPException(status_code=404, detail="数据源不存在")
        snapshot = service._health.snapshot(source_id)
        if snapshot is not None:
            return snapshot
        raise HTTPException(status_code=404, detail="数据源不存在")

    @app.get("/api/v1/metrics")
    async def list_metrics(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return [
            metric.model_dump(mode="json")
            for metric in service._resolver.repository.core_metrics
        ]

    @app.put("/api/v1/metrics")
    async def update_metrics(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        _ = tenant
        metric_urn = str(payload.get("metric_urn", "")).strip()
        if not metric_urn:
            raise HTTPException(status_code=400, detail="metric_urn 必填")
        patch = {key: value for key, value in payload.items() if key != "metric_urn"}
        repository = service._resolver.repository
        try:
            updated = repository.update_metric(metric_urn, patch)
        except ContractViolationError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return {"accepted": True, "metric": updated.model_dump(mode="json")}

    @app.get("/api/v1/metrics/{urn}/lineage")
    async def metric_lineage(
        urn: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        metric = service._resolver.repository.metric(urn)
        if metric is None:
            raise HTTPException(status_code=404, detail="指标不存在")
        return {
            "metric_urn": urn,
            "mappings": [
                mapping.model_dump(mode="json")
                for mapping in service._resolver.repository._mappings
                if mapping.metric_urn == urn
            ],
        }

    @app.get("/api/v1/policies")
    async def list_policies(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return policy_store.load()

    @app.patch("/api/v1/policies")
    async def patch_policies(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        _ = tenant
        if "policies" in payload and isinstance(payload["policies"], dict):
            source = payload["policies"]
        else:
            source = payload
        try:
            return policy_store.replace(source)
        except ContractViolationError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc

    def data_policy_document() -> dict[str, Any]:
        policies = data_policy_store.load()
        return {
            "version": "1.0.0",
            "policies": {
                scope: policy.model_dump(mode="json")
                for scope, policy in policies.items()
            },
        }

    @app.get("/api/v1/data-policies")
    async def list_data_policies(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return data_policy_document()

    @app.patch("/api/v1/data-policies")
    async def patch_data_policies(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        _ = tenant
        source = payload.get("policies") if isinstance(payload.get("policies"), dict) else payload
        try:
            data_policy_store.replace(source)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return data_policy_document()

    @app.get("/api/v1/audit")
    async def audit_log(tenant: str = Depends(require("admin:read"))):
        return await service._audit.query(tenant=tenant)

    @app.get("/api/v1/traces")
    async def traces(tenant: str = Depends(require("admin:read"))):
        return [
            trace.model_dump(mode="json")
            for trace in await service._trace_feedback.traces(tenant=tenant)
        ]

    @app.get("/api/v1/traces/v2")
    async def traces_v2(tenant: str = Depends(require("admin:read"))):
        return [
            trace.model_dump(mode="json")
            for trace in await service._trace_feedback.traces_v2(tenant=tenant)
        ]

    @app.get("/api/v1/traces/{trace_id}/replay")
    async def replay_trace(
        trace_id: str, tenant: str = Depends(require("admin:read"))
    ):
        for trace in await service._trace_feedback.traces(tenant=tenant):
            if trace.trace_id == trace_id:
                return trace.model_dump(mode="json")
        raise HTTPException(status_code=404, detail="轨迹不存在")

    @app.get("/api/v1/evaluations")
    async def evaluations(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return metrics.summary()

    @app.get("/api/v1/tenants")
    async def list_tenants(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return identity_registry.tenants()

    @app.get("/api/v1/tenants/{target_tenant}/members")
    async def list_members(
        target_tenant: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        return identity_registry.members(target_tenant)

    @app.get("/api/v1/roles")
    async def list_roles(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return identity_registry.roles()

    @app.post("/api/v1/tokens/revoke")
    async def revoke_token(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        _ = tenant
        token = str(payload.get("token", "")).strip()
        if not token:
            raise HTTPException(status_code=400, detail="token 必填")
        identity_registry.revoke(token)
        return {"revoked": True}

    return app


app = create_admin_app()
