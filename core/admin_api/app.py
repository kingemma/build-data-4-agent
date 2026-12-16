"""FastAPI /api/v1。前端不得直连 MCP Gateway、数据库或对象存储。"""

from __future__ import annotations

import base64
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import ValidationError

from core.auth_context import auth_context
from core.bi import BiService, BiStore
from core.catalog import AssetCatalog, AssetKind, AssetRecord, Namespace, SourceStore
from core.catalog.volume import VolumeFile, VolumeStore
from core.context_gateway.server import ContextGateway
from core.errors import AuthenticationError, ContractViolationError, PlatformError
from core.governance.data_policy import DataPolicyStore
from core.governance.evaluation_metrics import MetricsRegistry
from core.governance.identity_registry import IdentityRegistry
from core.governance.login_security import LoginSecurity
from core.governance.policy_store import PolicyStore
from core.identity import Identity, LocalTokenIssuer, PasswordAuthService
from core.infra import env_keys
from core.infra.paths import default_data_dir


def create_admin_app(gateway: ContextGateway | None = None) -> FastAPI:
    if gateway is None:
        import asyncio

        from core.context_gateway.server import create_gateway

        gateway = create_gateway()
        asyncio.run(gateway.service.initialize())

    app = FastAPI(title="Domain Data Platform Admin API", version="1.0.0")

    @app.get("/api/v1/health")
    async def health():
        return {"status": "ok", "service": "admin-api"}
    service = gateway.service
    permissions = service._permissions
    metrics: MetricsRegistry = service._metrics
    password_auth = PasswordAuthService.from_env()
    login_security = LoginSecurity(service._audit)
    app.state.login_security = login_security
    policy_store = PolicyStore()
    app.state.policy_store = policy_store
    data_policy_store = DataPolicyStore()
    app.state.data_policy_store = data_policy_store
    identity_registry = IdentityRegistry()
    app.state.identity_registry = identity_registry
    asset_catalog = AssetCatalog(default_data_dir() / "asset_catalog.json")
    app.state.asset_catalog = asset_catalog
    volume_store = VolumeStore(default_data_dir() / "volumes")
    app.state.volume_store = volume_store
    source_store = SourceStore(default_data_dir() / "sources.json")
    app.state.source_store = source_store

    def _extract_token(
        authorization: str | None, x_auth_token: str | None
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
        return token

    def _authorize_token(token: str) -> Identity:
        with auth_context(token):
            try:
                return permissions.authorize(token, "list_capabilities")
            except PlatformError as exc:
                raise HTTPException(status_code=403, detail=exc.message) from exc

    def require(scope: str):
        async def dependency(
            authorization: str | None = Header(default=None),
            x_auth_token: str | None = Header(default=None),
        ) -> str:
            token = _extract_token(authorization, x_auth_token)
            identity = _authorize_token(token)
            if scope not in identity.scopes:
                raise HTTPException(status_code=403, detail=f"缺少 scope: {scope}")
            with auth_context(token):
                yield identity.tenant
        return dependency

    def require_identity(scope: str):
        async def dependency(
            authorization: str | None = Header(default=None),
            x_auth_token: str | None = Header(default=None),
        ) -> Identity:
            token = _extract_token(authorization, x_auth_token)
            identity = _authorize_token(token)
            if scope not in identity.scopes:
                raise HTTPException(status_code=403, detail=f"缺少 scope: {scope}")
            with auth_context(token):
                yield identity
        return dependency

    def require_any_token():
        async def dependency(
            authorization: str | None = Header(default=None),
            x_auth_token: str | None = Header(default=None),
        ) -> str:
            token = _extract_token(authorization, x_auth_token)
            _authorize_token(token)
            with auth_context(token):
                yield token
        return dependency

    def require_token(scope: str):
        async def dependency(
            authorization: str | None = Header(default=None),
            x_auth_token: str | None = Header(default=None),
        ) -> str:
            token = _extract_token(authorization, x_auth_token)
            identity = _authorize_token(token)
            if scope not in identity.scopes:
                raise HTTPException(status_code=403, detail=f"缺少 scope: {scope}")
            with auth_context(token):
                yield token
        return dependency

    def _raise_platform(exc: PlatformError) -> None:
        if exc.code == "PERMISSION_DENIED":
            raise HTTPException(status_code=403, detail=exc.message) from exc
        if exc.code in {
            "PLAN_NOT_FOUND",
            "ASSET_NOT_FOUND",
            "PROFILE_NOT_FOUND",
            "ALERT_NOT_FOUND",
            "RULE_NOT_FOUND",
            "RUN_NOT_FOUND",
            "SUGGESTION_NOT_FOUND",
            "FIELD_NOT_FOUND",
            "PIPELINE_NOT_FOUND",
            "CONNECTOR_NOT_FOUND",
            "BUNDLE_NOT_FOUND",
            "TABLE_NOT_FOUND",
            "AGENT_NOT_FOUND",
            "AGENT_PIPELINE_NOT_FOUND",
            "AGENT_RUN_NOT_FOUND",
            "AGENT_PIPELINE_RUN_NOT_FOUND",
            "WORKSPACE_RULE_NOT_FOUND",
            "APPROVAL_NOT_FOUND",
            "MEMORY_NOT_FOUND",
            "BI_QUERY_NOT_FOUND",
            "BI_DASHBOARD_NOT_FOUND",
        }:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        if exc.code == "QUALITY_BLOCKED":
            raise HTTPException(status_code=409, detail=exc.message) from exc
        if exc.code in {
            "CONNECTOR_IN_USE",
            "PIPELINE_IN_USE",
            "CIRCUIT_OPEN",
            "APPROVAL_REQUIRED",
            "APPROVAL_CONFLICT",
            "AGENT_IN_USE",
            "AGENT_DISABLED",
            "AGENT_PIPELINE_DISABLED",
        }:
            raise HTTPException(status_code=409, detail=exc.message) from exc
        if exc.code in {"TOOL_NOT_ALLOWED", "INJECTION_BLOCKED"}:
            raise HTTPException(status_code=403, detail=exc.message) from exc
        if exc.code == "FACT_EXPIRED":
            raise HTTPException(status_code=410, detail=exc.message) from exc
        raise HTTPException(status_code=400, detail=exc.message) from exc

    def _parse_as_of(value: Any) -> datetime | None:
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise HTTPException(status_code=400, detail="as_of 必须为 ISO8601 字符串")
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"as_of 时间格式无效: {value}") from exc

    def _parse_dimensions(value: Any) -> list[str] | None:
        if value is None:
            return None
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise HTTPException(status_code=400, detail="dimensions 必须是字符串数组")
        return value

    def _parse_optional_limit(value: Any) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(status_code=400, detail="limit 必须为整数")
        return value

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

    @app.post("/api/v1/auth/obo")
    async def issue_obo_token(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        """签发 OBO token：actor 取自调用方身份，scope 只允许收窄不允许提权。"""
        subject = str(payload.get("subject", "")).strip()
        scopes = payload.get("scopes")
        if (
            not subject
            or not isinstance(scopes, list)
            or not scopes
            or any(not isinstance(item, str) or not item.strip() for item in scopes)
        ):
            raise HTTPException(status_code=400, detail="subject 和非空 scopes 数组必填")
        target_tenant = str(payload.get("tenant") or caller.tenant).strip()
        if target_tenant != caller.tenant:
            raise HTTPException(status_code=403, detail="禁止跨租户签发 OBO token")
        actor_scopes = payload.get("actor_scopes")
        if actor_scopes is None:
            actor_scopes = sorted(caller.scopes)
        if not isinstance(actor_scopes, list) or any(
            not isinstance(item, str) for item in actor_scopes
        ):
            raise HTTPException(status_code=400, detail="actor_scopes 必须是字符串数组")
        if not set(actor_scopes).issubset(caller.scopes):
            raise HTTPException(status_code=403, detail="actor_scopes 超出调用方 scope")
        actor = Identity(
            subject=caller.subject,
            tenant=caller.tenant,
            scopes=frozenset(actor_scopes),
            source=caller.source,
        )
        delegate = Identity(
            subject=subject, tenant=target_tenant, scopes=frozenset(scopes)
        )
        token = LocalTokenIssuer.from_env().issue(actor, on_behalf_of=delegate)
        return {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": int(os.getenv(env_keys.LOCAL_TOKEN_TTL, "3600")),
            "on_behalf_of": {
                "subject": delegate.subject,
                "tenant": delegate.tenant,
                "scopes": sorted(delegate.scopes),
            },
            "effective_scopes": sorted(actor.scopes & delegate.scopes),
        }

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
            "mirror_status": asset.mirror_status,
            "mirrored_at": asset.mirrored_at.isoformat() if asset.mirrored_at else None,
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
        registered = asset_catalog.register(asset, tenant=tenant)
        return asset_response(registered)

    @app.get("/api/v1/assets")
    async def list_assets(tenant: str = Depends(require("admin:read"))):
        return [asset_response(asset) for asset in asset_catalog.list(tenant=tenant)]

    @app.get("/api/v1/asset-namespaces/scopes")
    async def list_asset_namespace_scopes(tenant: str = Depends(require("admin:read"))):
        return [
            {"namespace": namespace, "scopes": scopes}
            for namespace, scopes in asset_catalog.list_scopes(tenant=tenant).items()
        ]

    @app.put("/api/v1/asset-namespaces/scopes/{namespace}")
    async def update_asset_namespace_scopes(
        namespace: str,
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:write")),
    ):
        scopes = payload.get("scopes")
        if not isinstance(scopes, list) or any(not isinstance(item, str) for item in scopes):
            raise HTTPException(status_code=400, detail="scopes 必须是字符串数组")
        try:
            asset_catalog.set_scopes(namespace, tenant=tenant, scopes=scopes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        clean = [item.strip() for item in scopes if item.strip()]
        return {"namespace": namespace, "scopes": clean}

    @app.get("/api/v1/assets/{full_name}")
    async def get_asset(
        full_name: str, tenant: str = Depends(require("admin:read"))
    ):
        asset = asset_catalog.get(full_name, tenant=tenant)
        if asset is None:
            raise HTTPException(status_code=404, detail="资产不存在")
        return asset_response(asset)

    @app.patch("/api/v1/assets/{full_name}/scopes")
    async def update_asset_scopes(
        full_name: str,
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:write")),
    ):
        scopes = payload.get("scopes")
        if not isinstance(scopes, list) or any(not isinstance(item, str) for item in scopes):
            raise HTTPException(status_code=400, detail="scopes 必须是字符串数组")
        try:
            asset = asset_catalog.set_asset_scopes(full_name, tenant=tenant, scopes=scopes)
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if asset is None:
            raise HTTPException(status_code=404, detail="资产不存在")
        return {
            **asset_response(asset),
            "effective_scopes": sorted(
                asset_catalog.effective_scopes(full_name, tenant=tenant)
            ),
        }

    def source_response(record: Any) -> dict[str, Any]:
        return record.model_dump(mode="json")

    @app.post("/api/v1/assets/{full_name}/sync")
    async def sync_external_asset(
        full_name: str, tenant: str = Depends(require("admin:write"))
    ):
        """external 资产免 ETL 镜像同步：校验镜像源已登记且健康后更新镜像状态。"""
        asset = asset_catalog.get(full_name, tenant=tenant)
        if asset is None:
            raise HTTPException(status_code=404, detail="资产不存在")
        if asset.kind != "external":
            raise HTTPException(status_code=400, detail="仅 external 资产支持镜像同步")
        source = source_store.get(asset.source_ref, tenant=tenant)
        if source is None:
            asset_catalog.set_mirror(full_name, tenant=tenant, status="failed")
            raise HTTPException(status_code=409, detail="镜像源未在数据源注册表登记")
        if source.health == "down":
            asset_catalog.set_mirror(full_name, tenant=tenant, status="failed")
            raise HTTPException(status_code=409, detail="镜像源健康状态为 down")
        updated = asset_catalog.set_mirror(
            full_name,
            tenant=tenant,
            status="mirrored",
            mirrored_at=datetime.now(timezone.utc),
        )
        if updated is None:
            raise HTTPException(status_code=400, detail="资产不是 external 类型")
        return asset_response(updated)

    # ---- 阶段 3：Volume 目录（原始文件纳管 + 可见性 ACL + 媒体文件摄入） ----

    MAX_VOLUME_FILE_BYTES = 10 * 1024 * 1024

    def volume_response(asset: AssetRecord, tenant: str) -> dict[str, Any]:
        stats = volume_store.stats(tenant=tenant, volume=asset.full_name)
        return {
            **asset_response(asset),
            "file_count": stats["file_count"],
            "total_bytes": stats["total_bytes"],
        }

    async def require_visible_volume(
        identity: Identity, full_name: str, *, tool: str = "volume_read",
        path: str = "",
    ) -> AssetRecord:
        asset = asset_catalog.get(full_name, tenant=identity.tenant)
        if asset is None or asset.kind != AssetKind.VOLUME:
            raise HTTPException(status_code=404, detail="Volume 不存在")
        if "admin:read" not in identity.scopes and not permissions.can_read_asset(
            identity, full_name
        ):
            await service._write_audit(
                subject=identity.subject, tenant=identity.tenant, tool=tool,
                param_summary={"volume": full_name, "path": path},
                decision="deny", reason="Volume 不可见", provenance_ids=[],
                duration_ms=0,
            )
            raise HTTPException(status_code=403, detail="Volume 不可见")
        return asset

    @app.post("/api/v1/volumes", status_code=201)
    async def create_volume(
        payload: dict[str, Any],
        identity: Identity = Depends(require_identity("admin:write")),
    ):
        scopes = payload.get("scopes", [])
        tags = payload.get("tags", [])
        if not isinstance(scopes, list) or any(not isinstance(item, str) for item in scopes):
            raise HTTPException(status_code=400, detail="scopes 必须是字符串数组")
        if not isinstance(tags, list) or any(not isinstance(item, str) for item in tags):
            raise HTTPException(status_code=400, detail="tags 必须是字符串数组")
        try:
            asset = AssetRecord(
                namespace=Namespace.parse(str(payload.get("namespace", ""))),
                kind=AssetKind.VOLUME,
                owner=str(payload.get("owner", "")),
                fields=payload.get("fields", {}),
                tags=[str(item) for item in tags],
                scopes=[str(item) for item in scopes],
            )
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if asset_catalog.get(asset.full_name, tenant=identity.tenant) is not None:
            raise HTTPException(status_code=409, detail="Volume 已存在")
        registered = asset_catalog.register(asset, tenant=identity.tenant)
        await service._write_audit(
            subject=identity.subject, tenant=identity.tenant, tool="volume_register",
            param_summary={"volume": registered.full_name}, decision="allow",
            reason="", provenance_ids=[], duration_ms=0,
        )
        return volume_response(registered, identity.tenant)

    @app.get("/api/v1/volumes")
    async def list_volumes(token: str = Depends(require_any_token())):
        identity = _authorize_token(token)
        items: list[dict[str, Any]] = []
        for asset in asset_catalog.list(tenant=identity.tenant):
            if asset.kind != AssetKind.VOLUME:
                continue
            if "admin:read" not in identity.scopes and not permissions.can_read_asset(
                identity, asset.full_name
            ):
                continue
            items.append(volume_response(asset, identity.tenant))
        return items

    @app.get("/api/v1/volumes/{full_name}/files")
    async def list_volume_files(
        full_name: str, token: str = Depends(require_any_token())
    ):
        identity = _authorize_token(token)
        await require_visible_volume(identity, full_name, tool="volume_list")
        return [
            record.model_dump(mode="json")
            for record in volume_store.list_files(
                tenant=identity.tenant, volume=full_name
            )
        ]

    @app.post("/api/v1/volumes/{full_name}/files", status_code=201)
    async def upload_volume_file(
        full_name: str,
        payload: dict[str, Any],
        identity: Identity = Depends(require_identity("admin:write")),
    ):
        asset = asset_catalog.get(full_name, tenant=identity.tenant)
        if asset is None or asset.kind != AssetKind.VOLUME:
            raise HTTPException(status_code=404, detail="Volume 不存在")
        path = str(payload.get("path", "")).strip()
        if not path:
            raise HTTPException(status_code=400, detail="path 必填")
        if "content_base64" in payload and payload["content_base64"] is not None:
            try:
                content = base64.b64decode(
                    str(payload["content_base64"]), validate=True
                )
            except (ValueError, TypeError) as exc:
                raise HTTPException(status_code=400, detail="content_base64 非法") from exc
        elif "content" in payload and payload["content"] is not None:
            content = str(payload["content"]).encode("utf-8")
        else:
            raise HTTPException(status_code=400, detail="content 或 content_base64 必填")
        if len(content) > MAX_VOLUME_FILE_BYTES:
            raise HTTPException(status_code=413, detail="文件超过 10MB 上限")
        metadata = payload.get("metadata", {})
        if not isinstance(metadata, dict):
            raise HTTPException(status_code=400, detail="metadata 必须是对象")
        media_type = str(payload.get("media_type") or "application/octet-stream")
        try:
            record = volume_store.add_file(
                tenant=identity.tenant,
                volume=full_name,
                path=path,
                content=content,
                media_type=media_type,
                metadata=metadata,
                created_by=identity.subject,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await service._write_audit(
            subject=identity.subject, tenant=identity.tenant, tool="volume_upload",
            param_summary={
                "volume": full_name, "path": record.path,
                "sha256": record.sha256, "size": record.size_bytes,
            },
            decision="allow", reason="", provenance_ids=[], duration_ms=0,
        )
        return record.model_dump(mode="json")

    @app.get("/api/v1/volumes/{full_name}/files/{file_path:path}")
    async def read_volume_file(
        full_name: str, file_path: str, token: str = Depends(require_any_token())
    ):
        identity = _authorize_token(token)
        await require_visible_volume(
            identity, full_name, tool="volume_read", path=file_path
        )
        try:
            record = volume_store.get_file(
                tenant=identity.tenant, volume=full_name, path=file_path
            )
            content = volume_store.read_file(
                tenant=identity.tenant, volume=full_name, path=file_path
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="Volume 文件不存在") from exc
        if record is None:
            raise HTTPException(status_code=404, detail="Volume 文件不存在")
        return {
            "file": record.model_dump(mode="json"),
            "content_base64": base64.b64encode(content).decode("ascii"),
        }

    @app.delete("/api/v1/volumes/{full_name}/files/{file_path:path}", status_code=204)
    async def delete_volume_file(
        full_name: str, file_path: str,
        identity: Identity = Depends(require_identity("admin:write")),
    ):
        asset = asset_catalog.get(full_name, tenant=identity.tenant)
        if asset is None or asset.kind != AssetKind.VOLUME:
            raise HTTPException(status_code=404, detail="Volume 不存在")
        try:
            deleted = volume_store.delete_file(
                tenant=identity.tenant, volume=full_name, path=file_path
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Volume 文件不存在")
        await service._write_audit(
            subject=identity.subject, tenant=identity.tenant, tool="volume_delete",
            param_summary={"volume": full_name, "path": file_path},
            decision="allow", reason="", provenance_ids=[], duration_ms=0,
        )

    @app.post("/api/v1/volumes/{full_name}/files/{file_path:path}/ingest")
    async def ingest_volume_file(
        full_name: str,
        file_path: str,
        payload: dict[str, Any] | None = None,
        identity: Identity = Depends(require_identity("admin:write")),
    ):
        from adapters.volume_media import VolumeMediaAdapter
        from core.models import SourceType

        payload = payload or {}
        asset = asset_catalog.get(full_name, tenant=identity.tenant)
        if asset is None or asset.kind != AssetKind.VOLUME:
            raise HTTPException(status_code=404, detail="Volume 不存在")
        try:
            record = volume_store.get_file(
                tenant=identity.tenant, volume=full_name, path=file_path
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if record is None:
            raise HTTPException(status_code=404, detail="Volume 文件不存在")
        requested_type = payload.get("source_type") or record.metadata.get("source_type")
        media = record.media_type.lower()
        tags = {tag.lower() for tag in asset.tags}
        if requested_type:
            try:
                source_type = SourceType(str(requested_type))
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail=f"不支持的 source_type: {requested_type}"
                ) from exc
        elif "video" in media or "video" in tags:
            source_type = SourceType.VIDEO
        elif "cua" in media or "cua" in tags or "trajectory" in tags:
            source_type = SourceType.COMPUTER_USE
        else:
            source_type = SourceType.BUSINESS_SYSTEM
        scopes = payload.get("scopes")
        if scopes is not None and (
            not isinstance(scopes, list)
            or any(not isinstance(item, str) or not item for item in scopes)
        ):
            raise HTTPException(status_code=400, detail="scopes 必须是字符串数组")
        try:
            adapter = VolumeMediaAdapter(
                volume_store,
                tenant=identity.tenant,
                volume=full_name,
                path=record.path,
                payload_store=service._resolver.payload_store,
                source_type=source_type,
                source_id=(str(payload["source_id"]) if payload.get("source_id") else None),
                scopes=scopes or asset.scopes or None,
            )
            count = await service.ingest(adapter)
        except HTTPException:
            raise
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PlatformError as exc:
            _raise_platform(exc)
        await service._write_audit(
            subject=identity.subject, tenant=identity.tenant, tool="volume_ingest",
            param_summary={
                "volume": full_name, "path": record.path,
                "source_type": source_type.value, "events": count,
            },
            decision="allow", reason="",
            provenance_ids=adapter.event_ids, duration_ms=0,
        )
        return {
            "volume": full_name,
            "path": record.path,
            "source_id": adapter.source_id,
            "source_type": source_type.value,
            "ingested": count,
            "event_ids": adapter.event_ids,
        }

    @app.get("/api/v1/sources")
    async def list_sources(tenant: str = Depends(require("admin:read"))):
        return [
            source_response(record) for record in source_store.list(tenant=tenant)
        ]

    @app.post("/api/v1/sources", status_code=201)
    async def create_source(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        source_id = str(payload.get("id", "")).strip()
        if not source_id:
            raise HTTPException(status_code=400, detail="数据源 id 必填")
        try:
            record = source_store.create(
                source_id=source_id,
                tenant=tenant,
                source_type=str(payload.get("type", "business_system")),
                health=str(payload.get("health", "unknown")),
            )
        except ValueError as exc:
            status = 409 if "已存在" in str(exc) else 400
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return source_response(record)

    @app.patch("/api/v1/sources/{source_id}")
    async def update_source(
        source_id: str,
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:write")),
    ):
        try:
            record = source_store.update(source_id, tenant=tenant, patch=payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if record is None:
            raise HTTPException(status_code=404, detail="数据源不存在")
        return source_response(record)

    @app.delete("/api/v1/sources/{source_id}", status_code=204)
    async def delete_source(
        source_id: str, tenant: str = Depends(require("admin:write"))
    ):
        if not source_store.delete(source_id, tenant=tenant):
            raise HTTPException(status_code=404, detail="数据源不存在")

    @app.post("/api/v1/sources/{source_id}/reconnect")
    async def reconnect_source(
        source_id: str, tenant: str = Depends(require("admin:write"))
    ):
        record = source_store.get(source_id, tenant=tenant)
        if record is None:
            raise HTTPException(status_code=404, detail="数据源不存在")
        snapshot = service._health.snapshot(source_id)
        health = "ok" if snapshot and snapshot["health"] == "ok" else "unknown"
        updated = source_store.set_health(source_id, tenant=tenant, health=health)
        return source_response(updated or record)

    @app.get("/api/v1/sources/{source_id}/health")
    async def source_health(
        source_id: str, tenant: str = Depends(require("admin:read"))
    ):
        record = source_store.get(source_id, tenant=tenant)
        if record is None:
            raise HTTPException(status_code=404, detail="数据源不存在")
        snapshot = service._health.snapshot(source_id)
        if snapshot is not None:
            return snapshot
        return {
            "source_id": record.id,
            "tenant": record.tenant,
            "health": record.health,
        }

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

    @app.get("/api/v1/metrics/{urn}/versions")
    async def list_metric_versions(
        urn: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        repository = service._resolver.repository
        if repository.metric(urn) is None:
            raise HTTPException(status_code=404, detail="指标不存在")
        return {
            "metric_urn": urn,
            "versions": [
                metric.model_dump(mode="json")
                for metric in repository.metric_versions(urn)
            ],
        }

    @app.post("/api/v1/metrics/{urn}/versions", status_code=201)
    async def create_metric_version(
        urn: str,
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:write")),
    ):
        _ = tenant
        try:
            created = service._resolver.repository.create_metric_version(urn, payload)
        except ContractViolationError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return {
            "created": created.model_dump(mode="json"),
            "versions": [
                metric.model_dump(mode="json")
                for metric in service._resolver.repository.metric_versions(urn)
            ],
        }

    @app.get("/api/v1/ontology")
    async def get_ontology(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        repository = service._resolver.repository
        return {
            "ontology": repository.ontology.model_dump(mode="json"),
            "versions": repository.ontology_versions(),
            "dimensions": [
                dimension.model_dump(mode="json")
                for dimension in repository.dimensions
            ],
            "views": [view.model_dump(mode="json") for view in repository.views],
        }

    @app.get("/api/v1/ontology/versions")
    async def list_ontology_versions(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return service._resolver.repository.ontology_versions()

    @app.get("/api/v1/ontology/versions/{version}")
    async def get_ontology_version(
        version: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        ontology = service._resolver.repository.ontology_version(version)
        if ontology is None:
            raise HTTPException(status_code=404, detail="本体版本不存在")
        return ontology.model_dump(mode="json")

    @app.post("/api/v1/ontology/versions", status_code=201)
    async def publish_ontology_version(
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:write")),
    ):
        _ = tenant
        try:
            ontology = service._resolver.repository.publish_ontology(payload)
        except ContractViolationError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return {
            "ontology": ontology.model_dump(mode="json"),
            "versions": service._resolver.repository.ontology_versions(),
        }

    @app.get("/api/v1/dimensions")
    async def list_dimensions(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        return [
            dimension.model_dump(mode="json")
            for dimension in service._resolver.repository.dimensions
        ]

    @app.post("/api/v1/dimensions")
    async def upsert_dimension(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        _ = tenant
        try:
            dimension = service._resolver.repository.upsert_dimension(payload)
        except (ContractViolationError, ValidationError) as exc:
            detail = exc.message if isinstance(exc, ContractViolationError) else str(exc)
            raise HTTPException(status_code=400, detail=detail) from exc
        return dimension.model_dump(mode="json")

    @app.get("/api/v1/metric-views")
    async def list_metric_views(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        repository = service._resolver.repository
        return {
            "version": repository.views_document.version,
            "views": [view.model_dump(mode="json") for view in repository.views],
        }

    @app.put("/api/v1/metric-views")
    async def upsert_metric_view(
        payload: dict[str, Any], tenant: str = Depends(require("admin:write"))
    ):
        _ = tenant
        try:
            view = service._resolver.repository.upsert_view(payload)
        except (ContractViolationError, ValidationError) as exc:
            detail = exc.message if isinstance(exc, ContractViolationError) else str(exc)
            raise HTTPException(status_code=400, detail=detail) from exc
        return view.model_dump(mode="json")

    @app.post("/api/v1/metric-views/{view_urn}/versions", status_code=201)
    async def create_metric_view_version(
        view_urn: str,
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:write")),
    ):
        _ = tenant
        try:
            view = service._resolver.repository.create_view_version(view_urn, payload)
        except ContractViolationError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return view.model_dump(mode="json")

    @app.post("/api/v1/semantic/compile")
    async def semantic_compile(
        payload: dict[str, Any], token: str = Depends(require_any_token())
    ):
        query = str(payload.get("query", "")).strip()
        if not query:
            raise HTTPException(status_code=400, detail="query 必填")
        try:
            return await service.compile_semantic_query(
                query,
                token,
                as_of=_parse_as_of(payload.get("as_of")),
                dimensions=_parse_dimensions(payload.get("dimensions")),
                filters=payload.get("filters"),
                limit=_parse_optional_limit(payload.get("limit")),
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/semantic/query")
    async def semantic_query(
        payload: dict[str, Any], token: str = Depends(require_any_token())
    ):
        query = str(payload.get("query", "")).strip()
        if not query:
            raise HTTPException(status_code=400, detail="query 必填")
        try:
            return await service.run_semantic_query(
                query,
                token,
                as_of=_parse_as_of(payload.get("as_of")),
                dimensions=_parse_dimensions(payload.get("dimensions")),
                filters=payload.get("filters"),
                limit=_parse_optional_limit(payload.get("limit")),
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/semantic/plans")
    async def list_semantic_plans(
        token: str = Depends(require_any_token())
    ):
        return await service.list_semantic_plans(token)

    @app.get("/api/v1/semantic/plans/{plan_id}")
    async def get_semantic_plan(
        plan_id: str, token: str = Depends(require_any_token())
    ):
        try:
            return await service.get_semantic_plan(plan_id, token)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/semantic/plans/{plan_id}/replay")
    async def replay_semantic_plan(
        plan_id: str, token: str = Depends(require_any_token())
    ):
        try:
            return await service.replay_semantic_plan(plan_id, token)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/retrieval/status")
    async def retrieval_status(token: str = Depends(require_any_token())):
        try:
            return await service.retrieval_status(token)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/retrieval/search")
    async def retrieval_search(
        payload: dict[str, Any], token: str = Depends(require_any_token())
    ):
        query = str(payload.get("query", "")).strip()
        if not query:
            raise HTTPException(status_code=400, detail="query 必填")
        raw_limit = payload.get("limit")
        limit: int | None = None
        if raw_limit is not None:
            if not isinstance(raw_limit, int) or isinstance(raw_limit, bool):
                raise HTTPException(status_code=400, detail="limit 必须为整数")
            limit = raw_limit
        try:
            return await service.retrieval_search(
                query,
                token,
                as_of=_parse_as_of(payload.get("as_of")),
                limit=limit,
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/retrieval/reindex")
    async def retrieval_reindex(token: str = Depends(require_token("admin:write"))):
        try:
            return await service.retrieval_reindex(token)
        except PlatformError as exc:
            _raise_platform(exc)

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
        try:
            return data_policy_document()
        except ContractViolationError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc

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

    # ---- 阶段 4：数据质量与治理闭环（Admin 内部能力，MCP 白名单仍冻结 7 工具） ----

    quality = service._quality

    def _quality_target(payload: dict[str, Any]):
        from core.quality.models import TargetSelector

        try:
            return TargetSelector.model_validate(
                {
                    "tenant": payload.get("tenant"),
                    "source_id": payload.get("source_id"),
                    "entity_type": payload.get("entity_type"),
                    "asset_ref": payload.get("asset_ref"),
                }
            )
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _quality_rule_payload(payload: dict[str, Any], rule_id: str | None = None) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="规则请求体必须为对象")
        data = dict(payload)
        if rule_id is not None:
            data["rule_id"] = rule_id
        target_value = data.get("target")
        if target_value is not None and not isinstance(target_value, dict):
            raise HTTPException(status_code=400, detail="target 必须为对象")
        if not data.get("rule_id"):
            raise HTTPException(status_code=400, detail="rule_id 必填")
        if not data.get("name"):
            raise HTTPException(status_code=400, detail="name 必填")
        if not data.get("type"):
            raise HTTPException(status_code=400, detail="type 必填")
        if not isinstance(data.get("params"), dict):
            raise HTTPException(status_code=400, detail="params 必须为对象")
        return data

    @app.get("/api/v1/quality/status")
    async def quality_status(tenant: str = Depends(require("admin:read"))):
        try:
            return quality.status(tenant)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/quality/rules")
    async def list_quality_rules(tenant: str = Depends(require("admin:read"))):
        try:
            return quality.list_rules(tenant)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/quality/rules")
    async def upsert_quality_rule(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        data = _quality_rule_payload(payload)
        try:
            rule = await quality.upsert_rule(
                data, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return rule.model_dump(mode="json")

    @app.put("/api/v1/quality/rules/{rule_id}")
    async def update_quality_rule(
        rule_id: str,
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        data = _quality_rule_payload(payload, rule_id=rule_id)
        try:
            rule = await quality.upsert_rule(
                data, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return rule.model_dump(mode="json")

    @app.delete("/api/v1/quality/rules/{rule_id}", status_code=204)
    async def delete_quality_rule(
        rule_id: str,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            await quality.delete_rule(
                rule_id, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/quality/run")
    async def run_quality_rules(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        rule_ids = payload.get("rule_ids")
        if rule_ids is not None and (
            not isinstance(rule_ids, list)
            or any(not isinstance(item, str) for item in rule_ids)
        ):
            raise HTTPException(status_code=400, detail="rule_ids 必须为字符串数组")
        try:
            run = await quality.run_rules(
                tenant=caller.tenant,
                actor=caller.subject,
                rule_ids=rule_ids,
                as_of=_parse_as_of(payload.get("as_of")),
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return run.model_dump(mode="json")

    @app.post("/api/v1/quality/rules/{rule_id}/run")
    async def run_quality_rule(
        rule_id: str,
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        body = payload or {}
        try:
            run = await quality.run_rules(
                tenant=caller.tenant,
                actor=caller.subject,
                rule_ids=[rule_id],
                as_of=_parse_as_of(body.get("as_of")),
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return run.model_dump(mode="json")

    @app.get("/api/v1/quality/runs")
    async def list_quality_runs(tenant: str = Depends(require("admin:read"))):
        return [run.model_dump(mode="json") for run in quality.list_runs(tenant)]

    @app.get("/api/v1/quality/runs/{run_id}")
    async def get_quality_run(run_id: str, tenant: str = Depends(require("admin:read"))):
        try:
            return quality.get_run(tenant, run_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/quality/profile")
    async def create_quality_profile(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            profile = await quality.create_profile(
                tenant=caller.tenant,
                actor=caller.subject,
                target=_quality_target(payload),
                as_of=_parse_as_of(payload.get("as_of")),
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return profile.model_dump(mode="json")

    @app.get("/api/v1/quality/profiles")
    async def list_quality_profiles(tenant: str = Depends(require("admin:read"))):
        return [item.model_dump(mode="json") for item in quality.list_profiles(tenant)]

    @app.get("/api/v1/quality/profiles/{profile_id}")
    async def get_quality_profile(
        profile_id: str, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return quality.get_profile(tenant, profile_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/quality/drift")
    async def compute_quality_drift(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        baseline_id = payload.get("baseline_profile_id")
        current_id = payload.get("current_profile_id")
        if not isinstance(baseline_id, str) or not baseline_id:
            raise HTTPException(status_code=400, detail="baseline_profile_id 必填")
        if not isinstance(current_id, str) or not current_id:
            raise HTTPException(status_code=400, detail="current_profile_id 必填")
        fields = payload.get("fields")
        if fields is not None and (
            not isinstance(fields, list)
            or any(not isinstance(item, str) for item in fields)
        ):
            raise HTTPException(status_code=400, detail="fields 必须为字符串数组")
        methods = payload.get("methods")
        if methods is not None and (
            not isinstance(methods, list)
            or any(not isinstance(item, str) for item in methods)
        ):
            raise HTTPException(status_code=400, detail="methods 必须为字符串数组")
        thresholds = payload.get("thresholds")
        if thresholds is not None and (
            not isinstance(thresholds, dict)
            or any(
                not isinstance(key, str)
                or isinstance(value, bool)
                or not isinstance(value, (int, float))
                for key, value in thresholds.items()
            )
        ):
            raise HTTPException(status_code=400, detail="thresholds 必须为数值映射")
        alert = payload.get("alert")
        if alert is not None and not isinstance(alert, bool):
            raise HTTPException(status_code=400, detail="alert 必须为布尔值")
        try:
            return await quality.compute_drift(
                tenant=caller.tenant,
                actor=caller.subject,
                baseline_profile_id=baseline_id,
                current_profile_id=current_id,
                fields=fields,
                methods=methods,
                threshold_overrides=thresholds,
                alert=alert,
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/quality/drift")
    async def list_quality_drift(tenant: str = Depends(require("admin:read"))):
        return [item.model_dump(mode="json") for item in quality.list_drift(tenant)]

    @app.get("/api/v1/quality/alerts")
    async def list_quality_alerts(
        status: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        return [
            item.model_dump(mode="json")
            for item in quality.list_alerts(tenant, status=status)
        ]

    @app.patch("/api/v1/quality/alerts/{alert_id}")
    async def update_quality_alert(
        alert_id: str,
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        action = str(payload.get("action") or "").strip()
        if action not in {"ack", "resolve", "reopen"}:
            raise HTTPException(status_code=400, detail="action 仅支持 ack / resolve / reopen")
        note = payload.get("note") or ""
        if not isinstance(note, str):
            raise HTTPException(status_code=400, detail="note 必须为字符串")
        try:
            updated = await quality.update_alert(
                tenant=caller.tenant,
                actor=caller.subject,
                alert_id=alert_id,
                action=action,
                note=note,
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return updated.model_dump(mode="json")

    @app.get("/api/v1/quality/blocks")
    async def list_quality_blocks(tenant: str = Depends(require("admin:read"))):
        return [item.model_dump(mode="json") for item in quality.list_blocks(tenant)]

    @app.get("/api/v1/quality/facts")
    async def list_quality_facts(tenant: str = Depends(require("admin:read"))):
        return [item.model_dump(mode="json") for item in quality.list_facts(tenant)]

    @app.post("/api/v1/quality/agent/analyze")
    async def quality_agent_analyze(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            return await quality.agent_analyze(
                tenant=caller.tenant,
                actor=caller.subject,
                target=_quality_target(payload),
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/quality/agent/suggestions")
    async def list_quality_suggestions(
        status: str | None = None,
        kind: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        return [
            item.model_dump(mode="json")
            for item in quality.list_suggestions(tenant, status=status, kind=kind)
        ]

    @app.post("/api/v1/quality/agent/suggestions/{suggestion_id}/accept")
    async def accept_quality_suggestion(
        suggestion_id: str,
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        note = (payload or {}).get("note") or ""
        if not isinstance(note, str):
            raise HTTPException(status_code=400, detail="note 必须为字符串")
        try:
            return await quality.accept_suggestion(
                tenant=caller.tenant,
                actor=caller.subject,
                suggestion_id=suggestion_id,
                note=note,
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/quality/agent/suggestions/{suggestion_id}/reject")
    async def reject_quality_suggestion(
        suggestion_id: str,
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        note = (payload or {}).get("note") or ""
        if not isinstance(note, str):
            raise HTTPException(status_code=400, detail="note 必须为字符串")
        try:
            return await quality.reject_suggestion(
                tenant=caller.tenant,
                actor=caller.subject,
                suggestion_id=suggestion_id,
                note=note,
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/quality/agent/diagnose")
    async def quality_agent_diagnose(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        alert_id = payload.get("alert_id")
        run_id = payload.get("run_id")
        if alert_id is not None and not isinstance(alert_id, str):
            raise HTTPException(status_code=400, detail="alert_id 必须为字符串")
        if run_id is not None and not isinstance(run_id, str):
            raise HTTPException(status_code=400, detail="run_id 必须为字符串")
        try:
            diagnosis = await quality.diagnose(
                tenant=caller.tenant,
                actor=caller.subject,
                alert_id=alert_id or None,
                run_id=run_id or None,
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return diagnosis.model_dump(mode="json")

    @app.get("/api/v1/quality/agent/runs")
    async def list_quality_agent_runs(tenant: str = Depends(require("admin:read"))):
        return [item.model_dump(mode="json") for item in quality.list_agent_runs(tenant)]

    # ---- 阶段 5：声明式管线、连接器、DAG 调度与 CI/CD Bundle（Admin 内部能力） ----

    from core.pipeline import (
        ConnectorDefinition,
        PipelineDefinition,
        PipelineService,
        TriggerType,
    )

    pipeline_service = PipelineService(
        audit=service._audit,
        quality=quality,
        volume_store=volume_store,
    )
    app.state.pipeline_service = pipeline_service

    def _parse_logical_date(value: Any) -> datetime | None:
        return _parse_as_of(value)

    @app.get("/api/v1/pipelines/status")
    async def pipeline_status(tenant: str = Depends(require("admin:read"))):
        try:
            return pipeline_service.status(tenant)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/connectors")
    async def list_connectors(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        try:
            return pipeline_service.list_connectors(tenant)
        except PlatformError as exc:
            _raise_platform(exc)

    def _connector_payload(payload: dict[str, Any], connector_id: str | None = None):
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="连接器请求体必须为对象")
        data = dict(payload)
        if connector_id is not None:
            data["connector_id"] = connector_id
        try:
            return ConnectorDefinition.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/connectors", status_code=201)
    async def create_connector(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        connector = _connector_payload(payload)
        try:
            stored = await pipeline_service.upsert_connector(
                connector, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return stored.model_dump(mode="json")

    @app.put("/api/v1/connectors/{connector_id}")
    async def update_connector(
        connector_id: str,
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        connector = _connector_payload(payload, connector_id=connector_id)
        try:
            stored = await pipeline_service.upsert_connector(
                connector, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return stored.model_dump(mode="json")

    @app.delete("/api/v1/connectors/{connector_id}", status_code=204)
    async def delete_connector(
        connector_id: str,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            await pipeline_service.delete_connector(
                connector_id, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/connectors/{connector_id}/test")
    async def test_connector(
        connector_id: str,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            return await pipeline_service.test_connector(
                connector_id, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/pipelines")
    async def list_pipelines(tenant: str = Depends(require("admin:read"))):
        try:
            return pipeline_service.list_pipelines(tenant)
        except PlatformError as exc:
            _raise_platform(exc)

    def _pipeline_payload(payload: dict[str, Any], pipeline_id: str | None = None):
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="管线请求体必须为对象")
        data = dict(payload)
        if pipeline_id is not None:
            data["pipeline_id"] = pipeline_id
        try:
            return PipelineDefinition.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/pipelines", status_code=201)
    async def create_pipeline(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        pipeline = _pipeline_payload(payload)
        try:
            stored = await pipeline_service.upsert_pipeline(
                pipeline, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return stored.model_dump(mode="json")

    @app.put("/api/v1/pipelines/{pipeline_id}")
    async def update_pipeline(
        pipeline_id: str,
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        pipeline = _pipeline_payload(payload, pipeline_id=pipeline_id)
        try:
            stored = await pipeline_service.upsert_pipeline(
                pipeline, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return stored.model_dump(mode="json")

    @app.delete("/api/v1/pipelines/{pipeline_id}", status_code=204)
    async def delete_pipeline(
        pipeline_id: str,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            await pipeline_service.delete_pipeline(
                pipeline_id, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/pipelines/runs")
    async def list_pipeline_runs(
        pipeline_id: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        return [
            run.model_dump(mode="json")
            for run in pipeline_service.list_runs(tenant, pipeline_id=pipeline_id)
        ]

    @app.get("/api/v1/pipelines/runs/{run_id}")
    async def get_pipeline_run(
        run_id: str, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return pipeline_service.get_run(tenant, run_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/pipelines/dag/run")
    async def run_pipeline_dag(
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        body = payload or {}
        pipeline_ids = body.get("pipeline_ids")
        if pipeline_ids is not None and (
            not isinstance(pipeline_ids, list)
            or any(not isinstance(item, str) for item in pipeline_ids)
        ):
            raise HTTPException(status_code=400, detail="pipeline_ids 必须为字符串数组")
        try:
            run = await pipeline_service.run_dag(
                tenant=caller.tenant,
                actor=caller.subject,
                pipeline_ids=pipeline_ids,
                logical_date=_parse_logical_date(body.get("logical_date")),
                trigger=TriggerType.MANUAL,
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return run.model_dump(mode="json")

    @app.post("/api/v1/pipelines/{pipeline_id}/run")
    async def run_pipeline(
        pipeline_id: str,
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        body = payload or {}
        logical_date = _parse_logical_date(body.get("logical_date"))
        idempotency_key = body.get("idempotency_key")
        if idempotency_key is not None and not isinstance(idempotency_key, str):
            raise HTTPException(status_code=400, detail="idempotency_key 必须为字符串")
        try:
            run = await pipeline_service.run_pipeline(
                pipeline_id,
                tenant=caller.tenant,
                actor=caller.subject,
                logical_date=logical_date,
                idempotency_key=idempotency_key,
                trigger=TriggerType.MANUAL,
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return run.model_dump(mode="json")

    @app.get("/api/v1/pipelines/dag/runs")
    async def list_pipeline_dag_runs(tenant: str = Depends(require("admin:read"))):
        return [run.model_dump(mode="json") for run in pipeline_service.list_dag_runs(tenant)]

    @app.get("/api/v1/pipelines/dag/runs/{dag_run_id}")
    async def get_pipeline_dag_run(
        dag_run_id: str, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return pipeline_service.get_dag_run(tenant, dag_run_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/pipelines/scheduler/tick")
    async def pipeline_scheduler_tick(
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        body = payload or {}
        now = _parse_logical_date(body.get("now"))
        try:
            return await pipeline_service.scheduler_tick(
                tenant=caller.tenant, actor=caller.subject, now=now
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/pipelines/scheduler/status")
    async def pipeline_scheduler_status(
        now: str | None = None, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return pipeline_service.scheduler_status(
                tenant, now=_parse_logical_date(now)
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/pipelines/tables")
    async def list_pipeline_tables(tenant: str = Depends(require("admin:read"))):
        return [
            table.model_dump(mode="json") for table in pipeline_service.list_tables(tenant)
        ]

    @app.get("/api/v1/pipelines/tables/{pipeline_id}/{layer_id}")
    async def get_pipeline_table(
        pipeline_id: str,
        layer_id: str,
        limit: int = 1000,
        tenant: str = Depends(require("admin:read")),
    ):
        if limit <= 0 or limit > 10000:
            raise HTTPException(status_code=400, detail="limit 必须在 1..10000 之间")
        try:
            return pipeline_service.get_table(
                tenant, pipeline_id, layer_id, limit=limit
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/pipelines/bundles", status_code=201)
    async def create_pipeline_bundle(
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        body = payload or {}
        label = body.get("label", "")
        version = body.get("version", "1.0.0")
        if not isinstance(label, str) or not isinstance(version, str):
            raise HTTPException(status_code=400, detail="label 与 version 必须为字符串")
        try:
            bundle = await pipeline_service.create_bundle(
                tenant=caller.tenant,
                actor=caller.subject,
                label=label,
                version=version,
            )
        except PlatformError as exc:
            _raise_platform(exc)
        return bundle.model_dump(mode="json")

    @app.get("/api/v1/pipelines/bundles")
    async def list_pipeline_bundles(tenant: str = Depends(require("admin:read"))):
        return [
            bundle.model_dump(mode="json")
            for bundle in pipeline_service.list_bundles(tenant)
        ]

    @app.get("/api/v1/pipelines/bundles/{bundle_id}")
    async def get_pipeline_bundle(
        bundle_id: str, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return pipeline_service.get_bundle(tenant, bundle_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/pipelines/bundles/{bundle_id}/verify")
    async def verify_pipeline_bundle(
        bundle_id: str,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            return await pipeline_service.verify_bundle(
                bundle_id, tenant=caller.tenant, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/pipelines/{pipeline_id}")
    async def get_pipeline(
        pipeline_id: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        try:
            return pipeline_service.get_pipeline_definition(pipeline_id).model_dump(
                mode="json"
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/connectors/{connector_id}")
    async def get_connector(
        connector_id: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        connector = pipeline_service.get_connector(connector_id)
        if connector is None:
            raise HTTPException(status_code=404, detail=f"连接器不存在: {connector_id}")
        return connector.model_dump(mode="json")

    # ---- 阶段 6：多 Agent、workspace_rule、Owner 审核、四层记忆与安全加固 ----

    from core.agents import (
        AgentDefinition,
        AgentPipelineDefinition,
        AgentService,
        MemoryLayer,
        WorkspaceRule,
        parse_time,
    )
    from core.security import SecurityService

    security_service = SecurityService(audit=service._audit)
    app.state.security_service = security_service
    agent_service = AgentService(
        gateway=service,
        audit=service._audit,
        security_service=security_service,
        quality_service=quality,
        pipeline_service=pipeline_service,
    )
    app.state.agent_service = agent_service
    memory_service = agent_service.memory_service
    app.state.memory_service = memory_service

    def _set_created_or_pending(response: Response, result: dict[str, Any]) -> None:
        response.status_code = 201 if result.get("applied") else 202

    def _default_workspace(value: str | None) -> str:
        return (value or "sales").strip() or "sales"

    # ---- 安全状态与熔断 ----

    @app.get("/api/v1/security/status")
    async def security_status(
        scope: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            return security_service.status(tenant, scope=scope)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/security/config")
    async def security_config(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        try:
            return security_service.settings.model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/security/inspect")
    async def security_inspect(
        payload: dict[str, Any],
        tenant: str = Depends(require("admin:read")),
    ):
        _ = tenant
        text = payload.get("text")
        if not isinstance(text, str):
            raise HTTPException(status_code=400, detail="text 必须为字符串")
        try:
            return security_service.inspect(text)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/security/circuit")
    async def security_circuit(
        scope: str = "sales",
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            return security_service.circuit_state(tenant, scope)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/security/circuit/reset")
    async def security_circuit_reset(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        scope = str(payload.get("scope") or "").strip()
        if not scope:
            raise HTTPException(status_code=400, detail="scope 必填")
        if caller.subject != "owner":
            raise HTTPException(status_code=403, detail="只有 Owner 可以重置熔断")
        try:
            return await security_service.reset_circuit(
                caller.tenant, scope, actor=caller.subject
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/security/actions/execute")
    async def security_execute_action(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        action = str(payload.get("action") or "").strip()
        if not action:
            raise HTTPException(status_code=400, detail="action 必填")
        params = payload.get("params")
        if params is not None and not isinstance(params, dict):
            raise HTTPException(status_code=400, detail="params 必须为对象")
        approval_id = payload.get("approval_id")
        try:
            return await agent_service.execute_action(
                action,
                dict(params or {}),
                caller=caller,
                approval_id=str(approval_id) if approval_id else None,
                reason=str(payload.get("reason") or ""),
            )
        except PlatformError as exc:
            _raise_platform(exc)

    # ---- Agent 定义 ----

    @app.get("/api/v1/agents")
    async def list_agents(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        try:
            return {
                "agents": [
                    agent.model_dump(mode="json")
                    for agent in agent_service.list_agents()
                ],
                "pipelines": [
                    pipeline.model_dump(mode="json")
                    for pipeline in agent_service.list_agent_pipelines()
                ],
            }
        except PlatformError as exc:
            _raise_platform(exc)

    def _agent_payload(payload: dict[str, Any], agent_id: str | None = None):
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Agent 请求体必须为对象")
        data = dict(payload)
        if agent_id is not None:
            data["agent_id"] = agent_id
        try:
            return AgentDefinition.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/agents")
    async def create_agent(
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        agent = _agent_payload(payload)
        try:
            result = await agent_service.propose_agent(
                agent, caller=caller, reason=str(payload.get("reason") or "")
            )
        except PlatformError as exc:
            _raise_platform(exc)
        _set_created_or_pending(response, result)
        return result

    @app.put("/api/v1/agents/{agent_id}")
    async def update_agent(
        agent_id: str,
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        agent = _agent_payload(payload, agent_id)
        try:
            result = await agent_service.propose_agent(
                agent, caller=caller, reason=str(payload.get("reason") or "")
            )
        except PlatformError as exc:
            _raise_platform(exc)
        _set_created_or_pending(response, result)
        return result

    @app.delete("/api/v1/agents/{agent_id}")
    async def delete_agent(
        agent_id: str,
        response: Response,
        reason: str = "",
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            result = await agent_service.propose_agent_delete(
                agent_id, caller=caller, reason=reason
            )
        except PlatformError as exc:
            _raise_platform(exc)
        if not result.get("applied"):
            response.status_code = 202
        return result

    @app.get("/api/v1/agents/{agent_id}")
    async def get_agent(
        agent_id: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        try:
            return agent_service.get_agent(agent_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/agents/{agent_id}/run")
    async def run_agent(
        agent_id: str,
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        objective = payload.get("objective")
        if not isinstance(objective, str) or not objective.strip():
            raise HTTPException(status_code=400, detail="objective 必填")
        params = payload.get("params")
        if params is not None and not isinstance(params, dict):
            raise HTTPException(status_code=400, detail="params 必须为对象")
        tool = payload.get("tool")
        if tool is not None and not isinstance(tool, str):
            raise HTTPException(status_code=400, detail="tool 必须为字符串")
        token_budget = payload.get("token_budget", 8000)
        if isinstance(token_budget, bool) or not isinstance(token_budget, int):
            raise HTTPException(status_code=400, detail="token_budget 必须为整数")
        session_id = payload.get("session_id")
        if session_id is not None and not isinstance(session_id, str):
            raise HTTPException(status_code=400, detail="session_id 必须为字符串")
        try:
            run = await agent_service.run_agent(
                agent_id,
                objective=objective,
                tenant=caller.tenant,
                actor=caller.subject,
                tool=tool,
                params=dict(params or {}),
                token_budget=token_budget,
                session_id=session_id,
            )
            return run.model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/agent-runs")
    async def list_agent_runs(
        agent_id: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            return [
                run.model_dump(mode="json")
                for run in agent_service.list_runs(tenant, agent_id=agent_id)
            ]
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/agent-runs/{run_id}")
    async def get_agent_run(
        run_id: str, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return agent_service.get_run(tenant, run_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    # ---- Agent 流水线 ----

    @app.get("/api/v1/agent-pipelines")
    async def list_agent_pipelines(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        try:
            return [
                pipeline.model_dump(mode="json")
                for pipeline in agent_service.list_agent_pipelines()
            ]
        except PlatformError as exc:
            _raise_platform(exc)

    def _agent_pipeline_payload(
        payload: dict[str, Any], pipeline_id: str | None = None
    ):
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="流水线请求体必须为对象")
        data = dict(payload)
        if pipeline_id is not None:
            data["pipeline_id"] = pipeline_id
        try:
            return AgentPipelineDefinition.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/agent-pipelines")
    async def create_agent_pipeline(
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        pipeline = _agent_pipeline_payload(payload)
        try:
            result = await agent_service.propose_agent_pipeline(
                pipeline, caller=caller, reason=str(payload.get("reason") or "")
            )
        except PlatformError as exc:
            _raise_platform(exc)
        _set_created_or_pending(response, result)
        return result

    @app.put("/api/v1/agent-pipelines/{pipeline_id}")
    async def update_agent_pipeline(
        pipeline_id: str,
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        pipeline = _agent_pipeline_payload(payload, pipeline_id)
        try:
            result = await agent_service.propose_agent_pipeline(
                pipeline, caller=caller, reason=str(payload.get("reason") or "")
            )
        except PlatformError as exc:
            _raise_platform(exc)
        _set_created_or_pending(response, result)
        return result

    @app.delete("/api/v1/agent-pipelines/{pipeline_id}")
    async def delete_agent_pipeline(
        pipeline_id: str,
        response: Response,
        reason: str = "",
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            result = await agent_service.propose_agent_pipeline_delete(
                pipeline_id, caller=caller, reason=reason
            )
        except PlatformError as exc:
            _raise_platform(exc)
        if not result.get("applied"):
            response.status_code = 202
        return result

    @app.get("/api/v1/agent-pipelines/{pipeline_id}")
    async def get_agent_pipeline(
        pipeline_id: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        try:
            return agent_service.get_agent_pipeline(pipeline_id).model_dump(
                mode="json"
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/agent-pipelines/{pipeline_id}/run")
    async def run_agent_pipeline(
        pipeline_id: str,
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        objective = payload.get("objective")
        if not isinstance(objective, str) or not objective.strip():
            raise HTTPException(status_code=400, detail="objective 必填")
        params = payload.get("params")
        if params is not None and not isinstance(params, dict):
            raise HTTPException(status_code=400, detail="params 必须为对象")
        token_budget = payload.get("token_budget", 8000)
        if isinstance(token_budget, bool) or not isinstance(token_budget, int):
            raise HTTPException(status_code=400, detail="token_budget 必须为整数")
        session_id = payload.get("session_id")
        if session_id is not None and not isinstance(session_id, str):
            raise HTTPException(status_code=400, detail="session_id 必须为字符串")
        try:
            run = await agent_service.run_pipeline(
                pipeline_id,
                objective=objective,
                tenant=caller.tenant,
                actor=caller.subject,
                params=dict(params or {}),
                token_budget=token_budget,
                session_id=session_id,
            )
            return run.model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/agent-pipeline-runs")
    async def list_agent_pipeline_runs(
        pipeline_id: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            return [
                run.model_dump(mode="json")
                for run in agent_service.list_pipeline_runs(
                    tenant, pipeline_id=pipeline_id
                )
            ]
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/agent-pipeline-runs/{run_id}")
    async def get_agent_pipeline_run(
        run_id: str, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return agent_service.get_pipeline_run(tenant, run_id).model_dump(
                mode="json"
            )
        except PlatformError as exc:
            _raise_platform(exc)

    # ---- 工作区规则 ----

    @app.get("/api/v1/workspace-rules")
    async def list_workspace_rules(tenant: str = Depends(require("admin:read"))):
        _ = tenant
        try:
            return [
                rule.model_dump(mode="json")
                for rule in agent_service.list_workspace_rules()
            ]
        except PlatformError as exc:
            _raise_platform(exc)

    def _workspace_rule_payload(payload: dict[str, Any], rule_id: str | None = None):
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="工作区规则请求体必须为对象")
        data = dict(payload)
        if rule_id is not None:
            data["rule_id"] = rule_id
        try:
            return WorkspaceRule.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/workspace-rules")
    async def create_workspace_rule(
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        rule = _workspace_rule_payload(payload)
        try:
            result = await agent_service.propose_workspace_rule(
                rule, caller=caller, reason=str(payload.get("reason") or "")
            )
        except PlatformError as exc:
            _raise_platform(exc)
        _set_created_or_pending(response, result)
        return result

    @app.put("/api/v1/workspace-rules/{rule_id}")
    async def update_workspace_rule(
        rule_id: str,
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        rule = _workspace_rule_payload(payload, rule_id)
        try:
            result = await agent_service.propose_workspace_rule(
                rule, caller=caller, reason=str(payload.get("reason") or "")
            )
        except PlatformError as exc:
            _raise_platform(exc)
        _set_created_or_pending(response, result)
        return result

    @app.delete("/api/v1/workspace-rules/{rule_id}")
    async def delete_workspace_rule(
        rule_id: str,
        response: Response,
        reason: str = "",
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            result = await agent_service.propose_workspace_rule_delete(
                rule_id, caller=caller, reason=reason
            )
        except PlatformError as exc:
            _raise_platform(exc)
        if not result.get("applied"):
            response.status_code = 202
        return result

    @app.get("/api/v1/workspace-rules/{rule_id}")
    async def get_workspace_rule(
        rule_id: str, tenant: str = Depends(require("admin:read"))
    ):
        _ = tenant
        try:
            return agent_service.get_workspace_rule(rule_id).model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    # ---- Owner 审批 ----

    @app.get("/api/v1/approvals")
    async def list_approvals(
        status: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            return [
                approval.model_dump(mode="json")
                for approval in agent_service.list_approvals(tenant, status=status)
            ]
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/approvals/{approval_id}")
    async def get_approval(
        approval_id: str, tenant: str = Depends(require("admin:read"))
    ):
        try:
            return agent_service.get_approval(tenant, approval_id).model_dump(
                mode="json"
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/approvals/{approval_id}/approve")
    async def approve_request(
        approval_id: str,
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        reason = str((payload or {}).get("reason") or "")
        try:
            approval = await agent_service.approve(
                approval_id, caller=caller, reason=reason
            )
            return approval.model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/approvals/{approval_id}/reject")
    async def reject_request(
        approval_id: str,
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        reason = str((payload or {}).get("reason") or "")
        try:
            approval = await agent_service.reject(
                approval_id, caller=caller, reason=reason
            )
            return approval.model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    # ---- 四层记忆 ----

    @app.get("/api/v1/memory/layers")
    async def memory_layers(
        workspace: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            return memory_service.status(tenant, _default_workspace(workspace))
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/memory")
    async def list_memory_entries(
        layer: str | None = None,
        workspace: str | None = None,
        session_id: str | None = None,
        key: str | None = None,
        q: str = "",
        tags: str | None = None,
        as_of: str | None = None,
        limit: int = 20,
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            layers = [layer] if layer else None
            entries = await memory_service.search(
                tenant=tenant,
                workspace=_default_workspace(workspace),
                query=q,
                layers=layers,
                session_id=session_id,
                key=key,
                tags=[item for item in (tags or "").split(",") if item.strip()],
                as_of=parse_time(as_of),
                limit=max(1, min(limit, 200)),
            )
            return [entry.model_dump(mode="json") for entry in entries]
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/memory")
    async def write_memory_entry(
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        layer_raw = payload.get("layer")
        if not isinstance(layer_raw, str) or not layer_raw:
            raise HTTPException(status_code=400, detail="layer 必填")
        try:
            layer = MemoryLayer(layer_raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"未知记忆层: {layer_raw}") from exc
        workspace = _default_workspace(payload.get("workspace"))
        if layer is MemoryLayer.SHARED:
            shared = payload.get("shared_workspaces")
            if not isinstance(shared, list):
                raise HTTPException(status_code=400, detail="shared_workspaces 必须为数组")
            try:
                result = await agent_service.propose_memory_share(
                    caller=caller,
                    shared_workspaces=[str(item) for item in shared],
                    workspace=workspace,
                    content=str(payload.get("content") or ""),
                    data=dict(payload.get("data") or {}),
                    tags=[str(item) for item in (payload.get("tags") or [])],
                    importance=float(payload.get("importance", 0.5)),
                    reason=str(payload.get("reason") or ""),
                )
            except PlatformError as exc:
                _raise_platform(exc)
            _set_created_or_pending(response, result)
            return result
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(status_code=400, detail="content 必填")
        try:
            entry = await memory_service.write(
                tenant=caller.tenant,
                workspace=workspace,
                layer=layer,
                content=content,
                actor=caller.subject,
                session_id=str(payload.get("session_id") or ""),
                key=str(payload.get("key") or ""),
                data=dict(payload.get("data") or {}),
                tags=[str(item) for item in (payload.get("tags") or [])],
                importance=float(payload.get("importance", 0.5)),
                ttl_seconds=(
                    int(payload["ttl_seconds"])
                    if payload.get("ttl_seconds") is not None
                    else None
                ),
                valid_from=parse_time(payload.get("valid_from")),
                valid_to=parse_time(payload.get("valid_to")),
            )
            response.status_code = 201
            return entry.model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/memory/share")
    async def share_memory(
        payload: dict[str, Any],
        response: Response,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        shared = payload.get("shared_workspaces")
        if not isinstance(shared, list) or not shared:
            raise HTTPException(status_code=400, detail="shared_workspaces 必须为非空数组")
        try:
            result = await agent_service.propose_memory_share(
                caller=caller,
                shared_workspaces=[str(item) for item in shared],
                workspace=_default_workspace(payload.get("workspace")),
                memory_id=str(payload["memory_id"]) if payload.get("memory_id") else None,
                content=(
                    str(payload["content"]) if payload.get("content") is not None else None
                ),
                data=dict(payload.get("data") or {}),
                tags=[str(item) for item in (payload.get("tags") or [])],
                importance=float(payload.get("importance", 0.5)),
                reason=str(payload.get("reason") or ""),
            )
        except PlatformError as exc:
            _raise_platform(exc)
        _set_created_or_pending(response, result)
        return result

    @app.post("/api/v1/memory/evict")
    async def evict_memory(
        payload: dict[str, Any] | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        body = payload or {}
        try:
            return await memory_service.evict_expired(
                tenant=caller.tenant,
                actor=caller.subject,
                workspace=body.get("workspace"),
                now=parse_time(body.get("now")),
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/memory/{memory_id}")
    async def get_memory_entry(
        memory_id: str,
        workspace: str | None = None,
        tenant: str = Depends(require("admin:read")),
    ):
        try:
            entry = await memory_service.get_entry(
                memory_id, tenant=tenant, workspace=_default_workspace(workspace)
            )
            return entry.model_dump(mode="json")
        except PlatformError as exc:
            _raise_platform(exc)

    @app.delete("/api/v1/memory/{memory_id}", status_code=204)
    async def delete_memory_entry(
        memory_id: str,
        workspace: str | None = None,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            await memory_service.delete_entry(
                memory_id,
                tenant=caller.tenant,
                workspace=_default_workspace(workspace),
                actor=caller.subject,
            )
        except PlatformError as exc:
            _raise_platform(exc)

    bi_service = BiService(
        gateway=service,
        audit=service._audit,
        store=BiStore(default_data_dir() / "bi.db"),
    )
    app.state.bi_service = bi_service

    @app.get("/api/v1/bi/status")
    async def bi_status(token: str = Depends(require_any_token())):
        try:
            return bi_service.status(token=token)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/bi/ask")
    async def bi_ask(payload: dict[str, Any], token: str = Depends(require_any_token())):
        question = payload.get("question")
        if not isinstance(question, str) or not question.strip():
            raise HTTPException(status_code=400, detail="question 必填")
        try:
            return await bi_service.ask(
                question,
                token=token,
                as_of=payload.get("as_of"),
                dimensions=_parse_dimensions(payload.get("dimensions")),
                filters=payload.get("filters"),
                chart_type=payload.get("chart_type", "auto"),
                limit=_parse_optional_limit(payload.get("limit")),
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/bi/queries")
    async def bi_queries(
        limit: int = 50, token: str = Depends(require_any_token())
    ):
        try:
            return {"queries": bi_service.list_queries(token=token, limit=limit)}
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/bi/queries/{query_id}")
    async def bi_query_detail(query_id: str, token: str = Depends(require_any_token())):
        try:
            return bi_service.get_query(query_id, token=token)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/bi/queries/{query_id}/drill")
    async def bi_drill(
        query_id: str,
        payload: dict[str, Any],
        token: str = Depends(require_any_token()),
    ):
        try:
            return await bi_service.drill(
                query_id,
                dimension=str(payload.get("dimension", "")),
                token=token,
                row=payload.get("row"),
                filters=payload.get("filters"),
                chart_type=payload.get("chart_type", "auto"),
                limit=_parse_optional_limit(payload.get("limit")),
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/bi/dashboards")
    async def bi_dashboards(token: str = Depends(require_any_token())):
        try:
            return {"dashboards": bi_service.list_dashboards(token=token)}
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/bi/dashboards", status_code=201)
    async def bi_create_dashboard(
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            return await bi_service.create_dashboard(payload, identity=caller)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.get("/api/v1/bi/dashboards/{dashboard_id}")
    async def bi_dashboard_detail(
        dashboard_id: str, token: str = Depends(require_any_token())
    ):
        try:
            return bi_service.get_dashboard(dashboard_id, token=token)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.put("/api/v1/bi/dashboards/{dashboard_id}")
    async def bi_update_dashboard(
        dashboard_id: str,
        payload: dict[str, Any],
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            return await bi_service.update_dashboard(
                dashboard_id, payload, identity=caller
            )
        except PlatformError as exc:
            _raise_platform(exc)

    @app.delete("/api/v1/bi/dashboards/{dashboard_id}", status_code=204)
    async def bi_delete_dashboard(
        dashboard_id: str,
        caller: Identity = Depends(require_identity("admin:write")),
    ):
        try:
            await bi_service.delete_dashboard(dashboard_id, identity=caller)
        except PlatformError as exc:
            _raise_platform(exc)

    @app.post("/api/v1/bi/dashboards/{dashboard_id}/refresh")
    async def bi_refresh_dashboard(
        dashboard_id: str, token: str = Depends(require_any_token())
    ):
        try:
            return await bi_service.refresh_dashboard(dashboard_id, token=token)
        except PlatformError as exc:
            _raise_platform(exc)

    return app


app = create_admin_app()
