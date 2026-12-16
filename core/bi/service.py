"""BI 问数与钻取服务：确定性语义聚合 + 显式过滤钻取 + 仪表盘持久化。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from core.auth_context import resolve_auth_token
from core.bi.models import (
    BiChartType,
    BiDashboard,
    BiFilter,
    BiQueryRecord,
    new_id,
    utc_now,
)
from core.bi.store import BiStore
from core.errors import ContractViolationError, PlatformError
from core.identity import Identity
from core.semantic_layer.compiler import QueryFilter


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_as_of(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _utc(value)
    if not isinstance(value, str):
        raise PlatformError("as_of 必须为 ISO8601 字符串", code="INVALID_PARAMETER")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PlatformError(f"as_of 时间格式无效: {value}", code="INVALID_PARAMETER") from exc
    return _utc(parsed)


def _parse_filters(raw: Any) -> list[BiFilter]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PlatformError("filters 必须为数组", code="INVALID_PARAMETER")
    cleaned: list[BiFilter] = []
    for item in raw:
        if isinstance(item, BiFilter):
            cleaned.append(item)
            continue
        if not isinstance(item, dict):
            raise PlatformError(
                "每个 filter 必须包含 dimension 与 value", code="INVALID_PARAMETER"
            )
        dimension = item.get("dimension")
        value = item.get("value")
        if not isinstance(dimension, str) or not dimension.strip():
            raise PlatformError("filter.dimension 必填", code="INVALID_PARAMETER")
        if value is None or isinstance(value, (dict, list)):
            raise PlatformError("filter.value 必填且为标量", code="INVALID_PARAMETER")
        text = str(value).strip()
        if not text:
            raise PlatformError("filter.value 不能为空", code="INVALID_PARAMETER")
        try:
            cleaned.append(BiFilter(dimension=dimension.strip(), value=text))
        except ValidationError as exc:
            raise ContractViolationError(f"过滤条件校验失败: {exc}") from exc
    return cleaned


class BiService:
    def __init__(self, *, gateway: Any, audit: Any, store: BiStore | None = None) -> None:
        self._gateway = gateway
        self._audit = audit
        self._store = store or BiStore()

    @property
    def store(self) -> BiStore:
        return self._store

    def _resolve_identity(
        self, token: str | None, identity: Identity | None
    ) -> Identity:
        if identity is not None:
            return identity
        return self._gateway._permissions.resolve(resolve_auth_token(token))

    async def _audit_write(
        self,
        *,
        subject: str,
        tenant: str,
        tool: str,
        params: dict[str, Any],
        decision: str = "allow",
        reason: str = "",
        provenance_ids: list[str] | None = None,
    ) -> None:
        await self._audit.record(
            subject=subject,
            tenant=tenant,
            tool=tool,
            param_summary=params,
            decision=decision,
            reason=reason,
            provenance_ids=provenance_ids or [],
            duration_ms=0,
        )

    @staticmethod
    def _resolve_chart(chart_type: str | None, dimensions: list[str]) -> BiChartType:
        raw = (chart_type or "auto").strip().lower()
        if raw == "auto":
            if not dimensions:
                return BiChartType.KPI
            if "day" in dimensions:
                return BiChartType.LINE
            return BiChartType.BAR
        try:
            return BiChartType(raw)
        except ValueError as exc:
            allowed = ", ".join(item.value for item in BiChartType)
            raise PlatformError(
                f"未知图表类型: {chart_type}（可选 auto/table/bar/line/pie/kpi）",
                code="INVALID_PARAMETER",
            ) from exc

    async def _execute(
        self,
        *,
        question: str,
        token: str | None,
        identity: Identity,
        as_of: Any = None,
        dimensions: list[str] | None = None,
        filters: list[BiFilter] | None = None,
        chart_type: str | None = "auto",
        limit: int | None = None,
    ) -> dict[str, Any]:
        explicit = _parse_filters(filters)
        query_filters = [
            QueryFilter(field="", dimension=item.dimension, value=item.value)
            for item in explicit
        ] or None
        result = await self._gateway.run_semantic_query(
            question,
            token,
            as_of=_parse_as_of(as_of),
            dimensions=dimensions or None,
            filters=query_filters,
            limit=limit,
        )
        plan = result["plan"]
        plan_dimensions = list(plan.get("dimensions") or [])
        resolved_chart = self._resolve_chart(chart_type, plan_dimensions)
        plan_filters = [
            BiFilter(dimension=item["dimension"], value=str(item["value"]))
            for item in plan.get("filters") or []
        ]
        repository = self._gateway._resolver.repository
        available_dimensions = [
            dimension.name
            for dimension in repository.dimensions
            if dimension.name not in plan_dimensions
        ]
        return {
            "question": question,
            "chart_type": resolved_chart,
            "plan": plan,
            "rows": result.get("result", []),
            "filters": plan_filters,
            "dimensions": plan_dimensions,
            "available_dimensions": available_dimensions,
            "provenance_ids": result.get("provenance_ids", []),
            "masked_columns": result.get("masked_columns", []),
            "views": result.get("views", []),
            "dimension_documents": result.get("dimensions", []),
        }

    async def ask(
        self,
        question: str,
        *,
        token: str | None = None,
        identity: Identity | None = None,
        as_of: Any = None,
        dimensions: list[str] | None = None,
        filters: list[Any] | None = None,
        chart_type: str | None = "auto",
        limit: int | None = None,
    ) -> dict[str, Any]:
        cleaned = (question or "").strip() if isinstance(question, str) else ""
        if not cleaned:
            raise PlatformError("问题不能为空", code="BI_QUESTION_REQUIRED")
        identity = self._resolve_identity(token, identity)
        try:
            executed = await self._execute(
                question=cleaned,
                token=token,
                identity=identity,
                as_of=as_of,
                dimensions=dimensions,
                filters=filters,
                chart_type=chart_type,
                limit=limit,
            )
        except PlatformError as exc:
            await self._audit_write(
                subject=identity.subject,
                tenant=identity.tenant,
                tool="bi_ask",
                params={"question": cleaned[:200]},
                decision="deny",
                reason=exc.message,
            )
            raise
        plan = executed["plan"]
        record = BiQueryRecord(
            query_id=new_id("biq"),
            tenant=identity.tenant,
            subject=identity.subject,
            question=cleaned,
            plan_id=plan["plan_id"],
            plan_hash=plan["plan_hash"],
            metric_urn=plan["metric_urn"],
            dimensions=executed["dimensions"],
            filters=executed["filters"],
            as_of=plan["as_of"],
            chart_type=executed["chart_type"],
            rows=executed["rows"],
            provenance_ids=executed["provenance_ids"],
            masked_columns=executed["masked_columns"],
            created_at=utc_now(),
        )
        self._store.save_query(record)
        await self._audit_write(
            subject=identity.subject,
            tenant=identity.tenant,
            tool="bi_ask",
            params={
                "query_id": record.query_id,
                "plan_id": record.plan_id,
                "metric_urn": record.metric_urn,
                "dimensions": record.dimensions,
                "filters": [item.model_dump() for item in record.filters],
                "chart_type": record.chart_type.value,
                "rows": len(record.rows),
            },
            provenance_ids=record.provenance_ids,
        )
        return self._result_payload(record, executed)

    def _result_payload(
        self, record: BiQueryRecord, executed: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "query_id": record.query_id,
            "question": record.question,
            "subject": record.subject,
            "chart_type": record.chart_type.value,
            "plan": executed["plan"],
            "rows": record.rows,
            "filters": [item.model_dump() for item in record.filters],
            "dimensions": record.dimensions,
            "available_dimensions": executed["available_dimensions"],
            "provenance_ids": record.provenance_ids,
            "masked_columns": record.masked_columns,
            "views": executed["views"],
            "dimension_documents": executed["dimension_documents"],
            "parent_query_id": record.parent_query_id,
            "drill_dimension": record.drill_dimension,
            "created_at": record.created_at.isoformat(),
        }

    async def drill(
        self,
        query_id: str,
        *,
        dimension: str,
        token: str | None = None,
        identity: Identity | None = None,
        row: dict[str, Any] | None = None,
        filters: list[Any] | None = None,
        chart_type: str | None = "auto",
        limit: int | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        parent = self._store.get_query(identity.tenant, query_id)
        if parent is None:
            raise PlatformError(
                f"BI 问题记录不存在: {query_id}", code="BI_QUERY_NOT_FOUND"
            )
        target = (dimension or "").strip() if isinstance(dimension, str) else ""
        if not target:
            raise PlatformError("钻取维度必填", code="BI_DRILL_DIMENSION_REQUIRED")
        repository = self._gateway._resolver.repository
        if repository.dimension(target) is None:
            raise PlatformError(f"未知维度: {target}", code="DIMENSION_NOT_FOUND")
        if target in parent.dimensions:
            raise PlatformError(
                f"钻取维度不能与父查询维度相同: {target}",
                code="BI_DRILL_DIMENSION_INVALID",
            )
        merged: dict[tuple[str, str], BiFilter] = {
            (item.dimension, item.value): item for item in parent.filters
        }
        if row is not None:
            if not isinstance(row, dict):
                raise PlatformError("row 必须为维度值字典", code="INVALID_PARAMETER")
            row_filters = _parse_filters(
                [
                    {"dimension": key, "value": value}
                    for key, value in row.items()
                    if value is not None
                ]
            )
            for item in row_filters:
                merged[(item.dimension, item.value)] = item
        for item in _parse_filters(filters):
            merged[(item.dimension, item.value)] = item
        combined = sorted(merged.values(), key=lambda item: (item.dimension, item.value))
        try:
            executed = await self._execute(
                question=parent.question,
                token=token,
                identity=identity,
                as_of=_parse_as_of(parent.as_of),
                dimensions=[target],
                filters=combined,
                chart_type=chart_type,
                limit=limit,
            )
        except PlatformError as exc:
            await self._audit_write(
                subject=identity.subject,
                tenant=identity.tenant,
                tool="bi_drill",
                params={
                    "parent_query_id": query_id,
                    "dimension": target,
                    "filters": [item.model_dump() for item in combined],
                },
                decision="deny",
                reason=exc.message,
            )
            raise
        plan = executed["plan"]
        record = BiQueryRecord(
            query_id=new_id("biq"),
            tenant=identity.tenant,
            subject=identity.subject,
            question=parent.question,
            plan_id=plan["plan_id"],
            plan_hash=plan["plan_hash"],
            metric_urn=plan["metric_urn"],
            dimensions=executed["dimensions"],
            filters=executed["filters"],
            as_of=plan["as_of"],
            chart_type=executed["chart_type"],
            rows=executed["rows"],
            provenance_ids=executed["provenance_ids"],
            masked_columns=executed["masked_columns"],
            parent_query_id=parent.query_id,
            drill_dimension=target,
            created_at=utc_now(),
        )
        self._store.save_query(record)
        await self._audit_write(
            subject=identity.subject,
            tenant=identity.tenant,
            tool="bi_drill",
            params={
                "query_id": record.query_id,
                "parent_query_id": parent.query_id,
                "dimension": target,
                "plan_id": record.plan_id,
                "filters": [item.model_dump() for item in record.filters],
                "chart_type": record.chart_type.value,
                "rows": len(record.rows),
            },
            provenance_ids=record.provenance_ids,
        )
        return self._result_payload(record, executed)

    def list_queries(
        self,
        *,
        token: str | None = None,
        identity: Identity | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        identity = self._resolve_identity(token, identity)
        records = self._store.list_queries(identity.tenant, limit=limit)
        return [self._query_summary(record) for record in records]

    @staticmethod
    def _query_summary(record: BiQueryRecord) -> dict[str, Any]:
        return {
            "query_id": record.query_id,
            "question": record.question,
            "subject": record.subject,
            "plan_id": record.plan_id,
            "metric_urn": record.metric_urn,
            "dimensions": record.dimensions,
            "filters": [item.model_dump() for item in record.filters],
            "chart_type": record.chart_type.value,
            "row_count": len(record.rows),
            "parent_query_id": record.parent_query_id,
            "drill_dimension": record.drill_dimension,
            "created_at": record.created_at.isoformat(),
        }

    def get_query(
        self,
        query_id: str,
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        record = self._store.get_query(identity.tenant, query_id)
        if record is None:
            raise PlatformError(
                f"BI 问题记录不存在: {query_id}", code="BI_QUERY_NOT_FOUND"
            )
        return {
            **self._query_summary(record),
            "plan_hash": record.plan_hash,
            "as_of": record.as_of,
            "rows": record.rows,
            "provenance_ids": record.provenance_ids,
            "masked_columns": record.masked_columns,
        }

    def _build_dashboard(
        self,
        payload: dict[str, Any],
        *,
        identity: Identity,
        dashboard_id: str,
        revision: int,
        created_at: datetime,
        owner: str | None = None,
    ) -> BiDashboard:
        try:
            return BiDashboard.model_validate(
                {
                    "dashboard_id": dashboard_id,
                    "tenant": identity.tenant,
                    "name": payload.get("name", ""),
                    "description": payload.get("description", ""),
                    "owner": payload.get("owner", owner or identity.subject),
                    "widgets": payload.get("widgets", []),
                    "revision": revision,
                    "created_at": created_at,
                    "updated_at": utc_now(),
                }
            )
        except ValidationError as exc:
            raise ContractViolationError(f"仪表盘校验失败: {exc}") from exc

    def list_dashboards(
        self,
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> list[dict[str, Any]]:
        identity = self._resolve_identity(token, identity)
        return [
            dashboard.model_dump(mode="json")
            for dashboard in self._store.list_dashboards(identity.tenant)
        ]

    def get_dashboard(
        self,
        dashboard_id: str,
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        dashboard = self._store.get_dashboard(identity.tenant, dashboard_id)
        if dashboard is None:
            raise PlatformError(
                f"仪表盘不存在: {dashboard_id}", code="BI_DASHBOARD_NOT_FOUND"
            )
        return dashboard.model_dump(mode="json")

    async def create_dashboard(
        self,
        payload: dict[str, Any],
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        if not isinstance(payload, dict):
            raise ContractViolationError("仪表盘请求体必须为对象")
        dashboard = self._build_dashboard(
            payload,
            identity=identity,
            dashboard_id=new_id("dash"),
            revision=1,
            created_at=utc_now(),
        )
        self._store.save_dashboard(dashboard)
        await self._audit_write(
            subject=identity.subject,
            tenant=identity.tenant,
            tool="bi_dashboard_upsert",
            params={
                "dashboard_id": dashboard.dashboard_id,
                "name": dashboard.name,
                "widgets": [widget.widget_id for widget in dashboard.widgets],
                "revision": dashboard.revision,
            },
        )
        return dashboard.model_dump(mode="json")

    async def update_dashboard(
        self,
        dashboard_id: str,
        payload: dict[str, Any],
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        existing = self._store.get_dashboard(identity.tenant, dashboard_id)
        if existing is None:
            raise PlatformError(
                f"仪表盘不存在: {dashboard_id}", code="BI_DASHBOARD_NOT_FOUND"
            )
        if not isinstance(payload, dict):
            raise ContractViolationError("仪表盘请求体必须为对象")
        merged = {
            "name": payload.get("name", existing.name),
            "description": payload.get("description", existing.description),
            "widgets": payload.get(
                "widgets",
                [widget.model_dump(mode="json") for widget in existing.widgets],
            ),
            "owner": payload.get("owner", existing.owner),
        }
        dashboard = self._build_dashboard(
            merged,
            identity=identity,
            dashboard_id=existing.dashboard_id,
            revision=existing.revision + 1,
            created_at=existing.created_at,
            owner=existing.owner,
        )
        self._store.save_dashboard(dashboard)
        await self._audit_write(
            subject=identity.subject,
            tenant=identity.tenant,
            tool="bi_dashboard_upsert",
            params={
                "dashboard_id": dashboard.dashboard_id,
                "name": dashboard.name,
                "widgets": [widget.widget_id for widget in dashboard.widgets],
                "revision": dashboard.revision,
            },
        )
        return dashboard.model_dump(mode="json")

    async def delete_dashboard(
        self,
        dashboard_id: str,
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        if not self._store.delete_dashboard(identity.tenant, dashboard_id):
            raise PlatformError(
                f"仪表盘不存在: {dashboard_id}", code="BI_DASHBOARD_NOT_FOUND"
            )
        await self._audit_write(
            subject=identity.subject,
            tenant=identity.tenant,
            tool="bi_dashboard_delete",
            params={"dashboard_id": dashboard_id},
        )
        return {"deleted": True, "dashboard_id": dashboard_id}

    async def refresh_dashboard(
        self,
        dashboard_id: str,
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        dashboard = self._store.get_dashboard(identity.tenant, dashboard_id)
        if dashboard is None:
            raise PlatformError(
                f"仪表盘不存在: {dashboard_id}", code="BI_DASHBOARD_NOT_FOUND"
            )
        results: list[dict[str, Any]] = []
        try:
            for widget in dashboard.widgets:
                executed = await self._execute(
                    question=widget.question,
                    token=token,
                    identity=identity,
                    as_of=_parse_as_of(widget.as_of),
                    dimensions=widget.dimensions or None,
                    filters=widget.filters or None,
                    chart_type=widget.chart_type.value,
                    limit=widget.limit,
                )
                results.append(
                    {
                        "widget_id": widget.widget_id,
                        "title": widget.title,
                        "chart_type": executed["chart_type"].value,
                        "plan": executed["plan"],
                        "rows": executed["rows"],
                        "provenance_ids": executed["provenance_ids"],
                        "masked_columns": executed["masked_columns"],
                        "available_dimensions": executed["available_dimensions"],
                    }
                )
        except PlatformError as exc:
            await self._audit_write(
                subject=identity.subject,
                tenant=identity.tenant,
                tool="bi_dashboard_refresh",
                params={"dashboard_id": dashboard_id},
                decision="deny",
                reason=exc.message,
            )
            raise
        await self._audit_write(
            subject=identity.subject,
            tenant=identity.tenant,
            tool="bi_dashboard_refresh",
            params={
                "dashboard_id": dashboard_id,
                "widgets": [item["widget_id"] for item in results],
                "rows": sum(len(item["rows"]) for item in results),
            },
        )
        return {
            "dashboard": dashboard.model_dump(mode="json"),
            "results": results,
        }

    def status(
        self,
        *,
        token: str | None = None,
        identity: Identity | None = None,
    ) -> dict[str, Any]:
        identity = self._resolve_identity(token, identity)
        dashboards = self._store.list_dashboards(identity.tenant)
        repository = self._gateway._resolver.repository
        return {
            "tenant": identity.tenant,
            "queries": self._store.count_queries(identity.tenant),
            "dashboards": len(dashboards),
            "chart_types": [item.value for item in BiChartType],
            "metrics": [
                {
                    "metric_urn": metric.metric_urn,
                    "display_name": metric.display_name,
                    "entity_type": metric.entity_type,
                    "unit": metric.unit,
                }
                for metric in repository.all_metrics
            ],
            "dimensions": [
                {
                    "name": dimension.name,
                    "display_name": dimension.display_name,
                    "entity_type": dimension.entity_type,
                    "kind": dimension.kind,
                    "allowed_values": list(dimension.allowed_values),
                }
                for dimension in repository.dimensions
            ],
        }
