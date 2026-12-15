"""Phase 1 能力评测执行器：数据集驱动校验目录 ACL、标签 ABAC、列级血缘与 Tracing v2。"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from core.catalog import AssetCatalog, AssetKind, AssetRecord, Namespace
from core.context_gateway import bootstrap_gateway
from core.context_gateway.permissions import PermissionGateway
from core.contract_validation import validate
from core.errors import PlatformError
from core.governance import AgentTraceV2
from core.governance.data_policy import DataPolicyStore
from core.governance.policy_store import PolicyStore
from core.identity import Identity, StaticIdentityProvider
from core.semantic_layer import SemanticRepository, SemanticResolver
from core.semantic_layer.lineage_store import ResolvedFactStore

DATASET_PATH = (
    Path(__file__).resolve().parent.parent / "datasets" / "phase1_cases.json"
)


def _load_dataset() -> dict[str, Any]:
    with DATASET_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def _permission_gateway(
    *,
    temp: Path,
    identity_scopes: list[str],
    policy: dict[str, Any] | None = None,
) -> PermissionGateway:
    policy_file = temp / "policies.yaml"
    PolicyStore(policy_file).replace({"sales:read": ["*"]})
    data_policy_file = temp / "data_policies.yaml"
    data_policy = DataPolicyStore(data_policy_file)
    data_policy.replace({"sales:read": policy} if policy else {})
    provider = StaticIdentityProvider(
        {
            "t": Identity(
                subject="phase1-eval",
                tenant="acme",
                scopes=frozenset(identity_scopes),
            )
        }
    )
    return PermissionGateway(
        provider,
        policy_store=PolicyStore(policy_file),
        data_policy_store=data_policy,
        asset_catalog=AssetCatalog(temp / "catalog.json"),
    )


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    isolate_runtime("phase1")
    dataset = _load_dataset()
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    with tempfile.TemporaryDirectory(prefix="phase1-eval-") as workspace:
        root = Path(workspace)

        for index, case in enumerate(dataset.get("catalog_cases", [])):
            temp = root / f"catalog-{index}"
            permissions = _permission_gateway(
                temp=temp, identity_scopes=case["identity_scopes"]
            )
            if case.get("asset_scopes") is not None:
                permissions._asset_catalog.register(
                    AssetRecord(
                        namespace=Namespace.parse(case["asset_ref"]),
                        kind=AssetKind.TABLE,
                        owner="phase1-eval",
                        tags=case.get("asset_tags", []),
                        scopes=case.get("asset_scopes", []),
                    ),
                    tenant="acme",
                )
            identity = permissions.resolve("t")
            actual = permissions.can_read_asset(identity, case["asset_ref"])
            check(
                f"P1-目录ACL {case['name']}",
                actual is case["expected"],
                f"actual={actual}",
            )

        for index, case in enumerate(dataset.get("tag_cases", [])):
            temp = root / f"tag-{index}"
            permissions = _permission_gateway(
                temp=temp, identity_scopes=["sales:read"], policy=case["policy"]
            )
            permissions._asset_catalog.register(
                AssetRecord(
                    namespace=Namespace.parse("analytics.sales.orders"),
                    kind=AssetKind.TABLE,
                    owner="phase1-eval",
                    tags=case.get("asset_tags", []),
                    scopes=["sales:read"],
                ),
                tenant="acme",
            )
            identity = permissions.resolve("t")
            actual = permissions.can_read_asset(identity, "analytics.sales.orders")
            check(
                f"P1-标签ABAC {case['name']}",
                actual is case["expected"],
                f"actual={actual}",
            )

        gateway = await bootstrap_gateway()
        service = gateway.service

        lineage_case = dataset["lineage_case"]
        repository = SemanticRepository()
        payload_store = service._resolver.payload_store
        events = await service._store.search(
            tenant="acme", query=lineage_case["query"], as_of=None, limit=20
        )
        as_of = max(event.event_time for event in events)
        lineage_path = root / "lineage.db"
        first = SemanticResolver(
            repository, payload_store, ResolvedFactStore(lineage_path)
        )
        resolved = await first.resolve(events, lineage_case["query"], as_of)
        fact_id = resolved[0].fact.fact_id if resolved else ""
        reloaded = SemanticResolver(
            repository, payload_store, ResolvedFactStore(lineage_path)
        ).get(fact_id)
        check(
            "P1-列级血缘 解析结果落盘且重启可还原",
            reloaded is not None
            and reloaded.metric.metric_urn == lineage_case["metric_urn"]
            and any(
                mapping.asset_ref == lineage_case["asset_ref"]
                and mapping.source_field == lineage_case["source_field"]
                for mapping in reloaded.mappings
            ),
            f"fact_id={fact_id}",
        )

        for case in dataset.get("tracing_cases", []):
            raised = False
            try:
                await service.search_context(
                    case["query"],
                    "token-sales-read",
                    token_budget=case["token_budget"],
                )
            except PlatformError:
                raised = True
            traces = await service._trace_feedback.traces_v2(
                tenant="acme", tool="search_context"
            )
            latest = traces[-1]
            validate(latest.model_dump(mode="json"), "agent_trace_v2.schema.json")
            ok = (
                latest.plan.get("intent") == case["query"]
                and latest.result.get("status") == case["expected_status"]
                and latest.root_cause.startswith(case["expected_root_cause"])
                and raised == (case["expected_status"] == "denied")
            )
            check(
                f"P1-TracingV2 {case['name']}",
                ok,
                f"status={latest.result.get('status')}, root_cause={latest.root_cause[:60]}",
            )

        success_fact_id = next(
            (
                fact["fact_id"]
                for fact in (
                    await service.search_context("订单金额", "token-sales-read")
                )["facts"]
            ),
            "",
        )
        feedback_trace = AgentTraceV2(
            session_id="0" * 32,
            span_id="0" * 16,
            subject="phase1-eval",
            tenant="acme",
            tool="search_context",
            params={"query": lineage_case["query"]},
            fact_ids=[success_fact_id],
            outcome_score=1.0,
            plan={"intent": lineage_case["query"], "tool": "search_context"},
            result={"status": "ok", "fact_count": 1},
        )
        await service._trace_feedback.record_v2(feedback_trace)
        scores = await service._trace_feedback.boosted_fact_ids(
            tenant="acme", query=lineage_case["query"]
        )
        check(
            "P1-TracingV2 v2 轨迹回流影响召回",
            bool(success_fact_id) and scores.get(success_fact_id) == 1.0,
            f"scores={scores}",
        )

        for name, ok, detail in results:
            print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
        await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
