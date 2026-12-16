"""Phase 3 能力评测执行器：混合检索召回/重排、权限零泄漏、预算收敛、Volume 媒体摄入。"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.catalog.models import AssetRecord, Namespace, AssetKind
from core.context_gateway import bootstrap_gateway
from core.errors import ComponentUnavailableError, PlatformError
from core.governance.data_policy import DataPolicyStore
from core.infra.adapters import KafkaEventStore
from core.models import ACL, EntityRef, SourceProvenance, SourceType, UnifiedEvent
from core.retrieval import (
    RetrievalDocument,
    load_retrieval_config,
)
from core.retrieval.providers import LocalHashEmbeddingProvider, LexicalReranker
from core.retrieval.runtime import build_retrieval_runtime

DATASET_PATH = Path(__file__).resolve().parent.parent / "datasets" / "retrieval_cases.json"


def _load_dataset() -> dict[str, Any]:
    with DATASET_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    isolate_runtime("phase3")
    dataset = _load_dataset()
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    config = load_retrieval_config()
    embedding = LocalHashEmbeddingProvider(
        model=config.embedding.model, dimension=config.embedding.dimension
    )
    vectors = await embedding.embed(["订单金额", "订单金额", "设备在线率"])
    norm = math.sqrt(sum(value * value for value in vectors[0]))
    check(
        "P3-向量基线 非占位常量且确定归一化",
        len(vectors[0]) == config.embedding.dimension
        and any(value != 0.0 for value in vectors[0])
        and vectors[0] == vectors[1]
        and vectors[0] != vectors[2]
        and math.isclose(norm, 1.0, rel_tol=1e-6),
        f"dim={len(vectors[0])}, norm={norm:.4f}",
    )

    http_runtime = build_retrieval_runtime(
        config,
        embedding_url="http://embedding.local/v1/embeddings",
        rerank_url="http://rerank.local/rerank",
    )
    endpoint_ok = (
        http_runtime.embedding_provider.describe()["provider"] == "http"
        and http_runtime.reranker.describe()["provider"] == "http"
        and http_runtime.embedding_provider.describe()["endpoint_configured"] is True
    )
    missing_fail_closed = False
    try:
        build_retrieval_runtime(
            config.model_copy(
                update={
                    "embedding": config.embedding.model_copy(
                        update={"provider": "http"}
                    )
                }
            )
        )
    except ComponentUnavailableError:
        missing_fail_closed = True
    check(
        "P3-端点配置 embedding/rerank 端点可配置且缺失 fail-closed",
        endpoint_ok and missing_fail_closed,
    )

    adapter_source = Path("core/infra/adapters.py").read_text(encoding="utf-8")
    check(
        "P3-Qdrant 占位移除 写入使用真实 embedding 向量",
        '"vector": [0.0]' not in adapter_source
        and "self._embedding.embed(" in adapter_source
        and "points/search" in adapter_source,
    )

    gateway = await bootstrap_gateway()
    service = gateway.service
    as_of = _parse_time(dataset["as_of"])
    status = await service.retrieval_status("token-sales-read")
    check(
        "P3-索引持久化 初始化后向量索引覆盖租户事件",
        status["index"]["documents"] == status["event_count"]
        and status["index"]["documents"] >= 82
        and status["embedding"]["provider"] == "local_hash",
        f"documents={status['index']['documents']}, events={status['event_count']}",
    )

    recalls: list[float] = []
    precisions: list[float] = []
    for case in dataset["queries"]:
        result = await service.retrieval_search(
            case["query"], case["token"], as_of=as_of, limit=10
        )
        hit_ids = [hit["doc_id"] for hit in result["hits"]]
        expected = set(case["expected_doc_ids"])
        found = expected & set(hit_ids)
        recall = len(found) / len(expected) if expected else 1.0
        precision = (
            len(expected & set(hit_ids)) / len(hit_ids) if hit_ids else 0.0
        )
        recalls.append(recall)
        precisions.append(precision)
        forbidden_absent = not (set(case["forbidden_doc_ids"]) & set(hit_ids))
        top_ok = (
            bool(result["hits"])
            and result["hits"][0]["source_type"]
            in case["expected_top_source_types"]
        )
        score_order = all(
            result["hits"][index]["score"] >= result["hits"][index + 1]["score"]
            for index in range(len(result["hits"]) - 1)
        )
        check(
            f"P3-召回与重排 {case['id']} {case['query']}",
            recall >= case["min_recall"]
            and precision >= case["min_precision"]
            and forbidden_absent
            and top_ok
            and score_order,
            f"recall={recall:.2f}, precision={precision:.2f}, hits={len(hit_ids)}",
        )
        if case.get("expected_metric") and case["query"] == "订单金额":
            package = await service.search_context(
                case["query"], case["token"], as_of=as_of
            )
            metrics = {fact["metric_urn"] for fact in package["facts"]}
            check(
                f"P3-检索接入 search_context {case['id']}",
                case["expected_metric"] in metrics
                and package["budget"]["token_used"]
                <= package["budget"]["token_limit"],
                f"metrics={sorted(metrics)}",
            )

    as_of_case = dataset["as_of_case"]
    as_of_result = await service.retrieval_search(
        as_of_case["query"],
        as_of_case["token"],
        as_of=_parse_time(as_of_case["as_of"]),
        limit=10,
    )
    as_of_ids = {hit["doc_id"] for hit in as_of_result["hits"]}
    check(
        "P3-as_of event_time 边界过滤",
        set(as_of_case["expected_doc_ids"]).issubset(as_of_ids)
        and not (set(as_of_case["forbidden_doc_ids"]) & as_of_ids),
        f"hits={sorted(as_of_ids)}",
    )

    deterministic_a = await service.retrieval_search(
        "订单金额", "token-sales-read", as_of=as_of
    )
    deterministic_b = await service.retrieval_search(
        "订单金额", "token-sales-read", as_of=as_of
    )
    check(
        "P3-确定性 同一查询两次排序与分数一致",
        [hit["doc_id"] for hit in deterministic_a["hits"]]
        == [hit["doc_id"] for hit in deterministic_b["hits"]]
        and [hit["score"] for hit in deterministic_a["hits"]]
        == [hit["score"] for hit in deterministic_b["hits"]],
        f"recall_avg={sum(recalls) / len(recalls):.2f}, precision_avg={sum(precisions) / len(precisions):.2f}",
    )

    leak = dataset["secret_leak_case"]
    secret_tenant = "acme"
    secret_event = UnifiedEvent(
        event_id=leak["secret_doc_id"],
        source_id="video:secret",
        source_type=SourceType.VIDEO,
        event_time=datetime(2026, 12, 3, tzinfo=timezone.utc),
        ingest_time=datetime(2026, 12, 3, 0, 0, 1, tzinfo=timezone.utc),
        entity_ref=EntityRef(type="video", id="secret-video"),
        payload_schema="urn:schema:video_frame:v1",
        payload_ref="s3://secret/video/frame-1.json",
        semantic_tags=["video", "订单机密视频"],
        provenance=SourceProvenance(
            adapter="eval", connector_version="1.0",
            upstream_cursor="2026-12-03T00:00:00Z",
        ),
        acl=ACL(tenant=secret_tenant, scopes=[leak["secret_scope"]]),
    )
    secret_payload_store = service._resolver.payload_store
    if hasattr(secret_payload_store, "add"):
        secret_payload_store.add(
            secret_event.payload_ref,
            {"video_ref": "secret-video", "subtitle": "订单机密视频"},
        )
    await service._store.append(secret_event)
    await service._retriever.index_documents(
        secret_tenant,
        [
            RetrievalDocument(
                doc_id=secret_event.event_id,
                tenant=secret_tenant,
                scopes=[leak["secret_scope"]],
                text=f"video 订单机密视频 {secret_event.payload_ref}",
                source_id=secret_event.source_id,
                source_type="video",
                entity_type="video",
                entity_id="secret-video",
                semantic_tags=list(secret_event.semantic_tags),
                event_time=secret_event.event_time,
                payload_ref=secret_event.payload_ref,
                payload_schema=secret_event.payload_schema,
            )
        ],
    )
    denied = await service.retrieval_search(
        leak["query"], leak["denied_token"], as_of=as_of
    )
    denied_ids = {hit["doc_id"] for hit in denied["hits"]}
    allowed = await service.retrieval_search(
        leak["query"], leak["allowed_token"], as_of=as_of
    )
    allowed_ids = {hit["doc_id"] for hit in allowed["hits"]}
    denied_audit = await service._audit.query(tenant="acme")
    denied_audit_hit = any(
        row["tool"] == "retrieval_search"
        and row["subject"] == "agent-sales"
        and "订单机密视频" in str(row.get("param_summary", ""))
        and leak["secret_doc_id"] not in (row.get("provenance_ids") or [])
        for row in denied_audit
    )
    check(
        "P3-权限零泄漏 未授权 scope 文档不可召回且可审计",
        leak["secret_doc_id"] not in denied_ids
        and denied["counts"]["denied_scope"] >= 1
        and leak["secret_doc_id"] in allowed_ids
        and denied_audit_hit,
        f"denied_hits={sorted(denied_ids)}, allowed_hits={sorted(allowed_ids)}",
    )

    row_case = dataset["row_policy_case"]
    from core.infra.paths import default_data_dir

    data_policy_store = DataPolicyStore(
        default_data_dir() / "eval_data_policy.yaml"
    )
    data_policy_store.replace(
        {
            row_case["scope"]: {
                "rows": [{
                    "field": row_case["field"],
                    "allowed_values": row_case["allowed_values"],
                }]
            }
        }
    )
    original_data_policy = service._permissions._data_policy_store
    service._permissions._data_policy_store = data_policy_store
    row_package = await service.search_context(
        row_case["query"], row_case["token"], as_of=as_of
    )
    row_fact = next(
        (
            fact for fact in row_package["facts"]
            if fact["metric_urn"] == "urn:metric:order_amount:v1"
        ),
        None,
    )
    row_provenance = set(row_fact["provenance"]) if row_fact else set()
    check(
        "P3-行策略前置过滤 越权行不参与聚合",
        row_fact is not None
        and row_fact["value"] == row_case["expected_value"]
        and row_provenance == set(row_case["expected_provenance"])
        and not (set(row_case["forbidden_provenance"]) & row_provenance),
        f"value={row_fact['value'] if row_fact else None}",
    )

    column_case = dataset["column_policy_case"]
    data_policy_store.replace(
        {
            column_case["scope"]: {
                "columns": {
                    column_case["asset"]: {"deny": column_case["deny"]}
                }
            }
        }
    )
    column_package = await service.search_context(
        column_case["query"], column_case["token"], as_of=as_of
    )
    column_audit = await service._audit.query(tenant="acme")
    check(
        "P3-列策略 越权列阻断 fact 并写审计",
        column_package["facts"] == []
        and any(
            row["decision"] == "deny" and "列策略" in row["reason"]
            for row in column_audit
        ),
    )
    service._permissions._data_policy_store = original_data_policy

    budget_case = dataset["budget_case"]
    budget_counts: list[int] = []
    budget_ok = True
    for budget in budget_case["budgets"]:
        package = await service.search_context(
            budget_case["query"], budget_case["token"],
            as_of=as_of, token_budget=budget,
        )
        if package["budget"]["token_used"] > package["budget"]["token_limit"]:
            budget_ok = False
        budget_counts.append(len(package["facts"]))
    check(
        "P3-token budget 收敛 预算内截断且随预算单调",
        budget_ok
        and budget_counts == sorted(budget_counts)
        and budget_counts[-1] >= 1,
        f"counts={budget_counts}",
    )

    volume_case = dataset["volume_case"]
    client = TestClient(create_admin_app(gateway))
    admin_headers = {"X-Auth-Token": "token-admin"}
    content = "\n".join(
        json.dumps(record, ensure_ascii=False)
        for record in volume_case["records"]
    )
    created = client.post(
        "/api/v1/volumes",
        headers=admin_headers,
        json={
            "namespace": volume_case["namespace"],
            "owner": volume_case["owner"],
            "tags": volume_case["tags"],
            "scopes": volume_case["scopes"],
        },
    )
    uploaded = client.post(
        f"/api/v1/volumes/{volume_case['namespace']}/files",
        headers=admin_headers,
        json={
            "path": volume_case["path"],
            "content": content,
            "media_type": "application/x-ndjson",
            "metadata": {"source_type": "video"},
        },
    )
    ingested = client.post(
        f"/api/v1/volumes/{volume_case['namespace']}/files/{volume_case['path']}/ingest",
        headers=admin_headers,
        json={},
    )
    allowed_volume = client.get(
        f"/api/v1/volumes/{volume_case['namespace']}/files",
        headers={"X-Auth-Token": volume_case["allowed_token"]},
    )
    denied_volume = client.get(
        f"/api/v1/volumes/{volume_case['namespace']}/files",
        headers={"X-Auth-Token": volume_case["denied_token"]},
    )
    volume_hits = await service.retrieval_search(
        volume_case["query"], volume_case["allowed_token"], as_of=as_of
    )
    volume_denied_hits = await service.retrieval_search(
        volume_case["query"], volume_case["denied_token"], as_of=as_of
    )
    video = await service.describe_video(
        volume_case["video_ref"], volume_case["allowed_token"]
    )
    subtitles = [item["text"] for item in video["content"]["subtitles"]]
    volume_audit = await service._audit.query(tenant="acme")
    volume_tools = {row["tool"] for row in volume_audit}
    check(
        "P3-Volume 目录 文件纳管/ACL/摄入/检索/describe_video 端到端",
        created.status_code == 201
        and uploaded.status_code == 201
        and ingested.status_code == 200
        and ingested.json()["ingested"] == len(volume_case["records"])
        and allowed_volume.status_code == 200
        and len(allowed_volume.json()) == 1
        and denied_volume.status_code == 403
        and any(
            hit["source_id"]
            == f"volume:{volume_case['namespace']}:{volume_case['path']}"
            for hit in volume_hits["hits"]
        )
        and volume_denied_hits["hits"] == []
        and volume_case["expected_subtitle"] in subtitles
        and video["content"]["backend"] == "baseline_offline"
        and {"volume_upload", "volume_ingest", "volume_list"}.issubset(volume_tools),
        (
            f"upload={uploaded.status_code}, ingest={ingested.status_code}, "
            f"hits={len(volume_hits['hits'])}, denied={denied_volume.status_code}"
        ),
    )

    for name, ok, detail in results:
        print(
            f"[{'PASS' if ok else 'FAIL'}] {name}"
            + (f" — {detail}" if detail else "")
        )
    await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
