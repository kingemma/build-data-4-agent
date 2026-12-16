"""Phase 3（真实检索与多模态）：混合检索、端点配置、权限前置过滤、Volume 目录与媒体管线。"""

from __future__ import annotations

import base64
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from core.admin_api.app import create_admin_app
from core.catalog.volume import VolumeStore, normalize_volume_path
from core.context_gateway import bootstrap_gateway
from core.errors import ComponentUnavailableError, PlatformError
from core.governance.data_policy import DataPolicyStore
from core.infra.adapters import KafkaEventStore
from core.models import ACL, EntityRef, SourceProvenance, SourceType, UnifiedEvent
from core.retrieval import (
    HttpEmbeddingProvider,
    HttpReranker,
    HybridRetriever,
    RetrievalConfig,
    RetrievalDocument,
    VectorIndexStore,
    load_retrieval_config,
    save_retrieval_config,
)
from core.retrieval.providers import (
    LexicalReranker,
    LocalHashEmbeddingProvider,
)
from core.retrieval.runtime import build_retrieval_runtime


def test_retrieval_config_loads_and_validates(tmp_path: Path):
    config = load_retrieval_config()
    assert config.version == "1.0.0"
    assert config.embedding.provider == "local_hash"
    assert config.hybrid.candidate_k >= config.hybrid.top_k

    custom = config.model_copy(deep=True)
    custom.hybrid.keyword_weight = 0.5
    target = tmp_path / "retrieval.yaml"
    save_retrieval_config(custom, target)
    reloaded = load_retrieval_config(target)
    assert reloaded.hybrid.keyword_weight == 0.5

    broken = tmp_path / "broken.yaml"
    broken.write_text("version: '1.0.0'\n", encoding="utf-8")
    with pytest.raises(PlatformError) as exc:
        load_retrieval_config(broken)
    assert exc.value.code == "CONTRACT_VIOLATION"

    with pytest.raises(PlatformError) as exc:
        load_retrieval_config(tmp_path / "missing.yaml")
    assert exc.value.code == "CONTRACT_VIOLATION"


async def test_local_hash_embedding_is_deterministic_normalized_and_not_placeholder():
    provider = LocalHashEmbeddingProvider(model="local-hash-v1", dimension=256)
    first = (await provider.embed(["华东区订单金额", "设备在线率"]))[0]
    second = (await provider.embed(["华东区订单金额", "设备在线率"]))[0]
    assert len(first) == 256
    assert first == second
    assert any(value != 0.0 for value in first)
    assert math.isclose(math.sqrt(sum(v * v for v in first)), 1.0, rel_tol=1e-6)
    unrelated = (await provider.embed(["车间巡检字幕"]))[0]
    assert first != unrelated
    assert provider.describe()["endpoint_configured"] is False


async def test_http_embedding_and_rerank_providers_use_configured_endpoints():
    captured: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append((str(request.url), body))
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": index, "embedding": [1.0, 0.0, 0.5, 0.25]}
                        for index, _ in enumerate(body["input"])
                    ]
                },
            )
        if request.url.path.endswith("/rerank"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": index, "relevance_score": score}
                        for index, score in enumerate([0.2, 0.9])
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    runtime = build_retrieval_runtime(
        load_retrieval_config(),
        embedding_url="http://models.local/v1/embeddings",
        embedding_model="embed-v2",
        embedding_api_key="secret",
        rerank_url="http://models.local/rerank",
        rerank_model="rerank-v2",
        rerank_api_key="secret",
        transport=transport,
    )
    assert runtime.embedding_provider.describe()["provider"] == "http"
    assert runtime.embedding_provider.describe()["endpoint_configured"] is True
    assert runtime.reranker.describe()["provider"] == "http"

    vectors = await runtime.embedding_provider.embed(["订单金额", "设备告警"])
    assert len(vectors) == 2 and vectors[0] == [1.0, 0.0, 0.5, 0.25]
    assert captured[0][1]["model"] == "embed-v2"
    assert captured[0][1]["input"] == ["订单金额", "设备告警"]

    scores = await runtime.reranker.rerank("订单", ["不相关", "订单金额"])
    assert scores == [0.2, 0.9]
    assert captured[1][1]["query"] == "订单"
    assert captured[1][1]["documents"] == ["不相关", "订单金额"]


async def test_http_providers_fail_closed_on_endpoint_error():
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    embedder = HttpEmbeddingProvider(
        endpoint="http://models.local/v1/embeddings",
        model="embed-v2",
        transport=httpx.MockTransport(failing),
    )
    with pytest.raises(PlatformError) as exc:
        await embedder.embed(["订单"])
    assert exc.value.code == "EMBEDDING_UNAVAILABLE"

    reranker = HttpReranker(
        endpoint="http://models.local/rerank",
        model="rerank-v2",
        transport=httpx.MockTransport(failing),
    )
    with pytest.raises(PlatformError) as exc:
        await reranker.rerank("订单", ["a"])
    assert exc.value.code == "RERANK_UNAVAILABLE"

    config = load_retrieval_config()
    missing = config.model_copy(
        update={"embedding": config.embedding.model_copy(update={"provider": "http"})}
    )
    with pytest.raises(ComponentUnavailableError):
        build_retrieval_runtime(missing)


def test_vector_index_prefilters_tenant_scope_and_as_of(tmp_path: Path):
    index = VectorIndexStore(tmp_path / "index.db")
    early = datetime(2026, 12, 1, tzinfo=timezone.utc)
    late = datetime(2026, 12, 10, tzinfo=timezone.utc)
    documents = [
        RetrievalDocument(
            doc_id="doc-acme-sales", tenant="acme", scopes=["sales:read"],
            text="华东区订单金额", event_time=early,
        ),
        RetrievalDocument(
            doc_id="doc-acme-video", tenant="acme", scopes=["video:read"],
            text="视频帧字幕", event_time=early,
        ),
        RetrievalDocument(
            doc_id="doc-beta-sales", tenant="beta", scopes=["sales:read"],
            text="海外订单金额", event_time=early,
        ),
        RetrievalDocument(
            doc_id="doc-acme-late", tenant="acme", scopes=["sales:read"],
            text="未来订单", event_time=late,
        ),
    ]
    vectors = [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0], [0.5, 0.5]]
    index.upsert("acme", [documents[0], documents[1], documents[3]], [vectors[0], vectors[1], vectors[3]], model="m")
    index.upsert("beta", [documents[2]], [vectors[2]], model="m")

    sales = index.fetch_candidates(
        tenant="acme", allowed_scopes={"sales:read"},
        as_of=datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    assert [doc.doc_id for doc in sales] == ["doc-acme-sales"]

    all_scopes = index.fetch_candidates(
        tenant="acme", allowed_scopes={"sales:read", "video:read"}, as_of=None
    )
    assert {doc.doc_id for doc in all_scopes} == {"doc-acme-sales", "doc-acme-video", "doc-acme-late"}
    # 跨租户文档永远不会出现在 acme 候选中
    assert all(doc.tenant == "acme" for doc in all_scopes)
    assert index.stats(tenant="acme")["documents"] == 3
    assert index.get_vectors("acme", ["doc-acme-sales"], model="m")["doc-acme-sales"] == [1.0, 0.0]


async def test_hybrid_retriever_prefilters_and_is_deterministic(tmp_path: Path):
    config = load_retrieval_config()
    retriever = HybridRetriever(
        config=config,
        embedding_provider=LocalHashEmbeddingProvider(model="local-hash-v1", dimension=256),
        reranker=LexicalReranker(model="lexical-v1"),
        index=VectorIndexStore(tmp_path / "index.db"),
    )
    early = datetime(2026, 12, 1, tzinfo=timezone.utc)
    documents = [
        RetrievalDocument(
            doc_id="sales-1", tenant="acme", scopes=["sales:read"],
            text="华东区订单金额 12000", event_time=early,
        ),
        RetrievalDocument(
            doc_id="video-x", tenant="acme", scopes=["video:read"],
            text="华东区订单金额 视频字幕", event_time=early,
        ),
        RetrievalDocument(
            doc_id="beta-1", tenant="beta", scopes=["sales:read"],
            text="华东区订单金额 300", event_time=early,
        ),
    ]
    first = await retriever.rank_documents(
        "华东区订单金额",
        documents,
        tenant="acme",
        allowed_scopes={"sales:read"},
    )
    second = await retriever.rank_documents(
        "华东区订单金额",
        documents,
        tenant="acme",
        allowed_scopes={"sales:read"},
    )
    assert [hit.doc_id for hit in first] == ["sales-1"]
    assert [hit.model_dump() for hit in first] == [hit.model_dump() for hit in second]
    assert first[0].keyword_score > 0 and first[0].rerank_score > 0
    assert first[0].vector_score > 0
    assert index_count(retriever) == 1  # 只有通过前置过滤的可见文档进入嵌入索引

    assert await retriever.rank_documents("", [], tenant="acme", allowed_scopes={"sales:read"}) == []


def index_count(retriever: HybridRetriever) -> int:
    return retriever.index.stats()["documents"]


async def test_gateway_retrieval_prefilters_and_audits(gateway):
    status = await gateway.service.retrieval_status("token-sales-read")
    assert status["embedding"]["provider"] == "local_hash"
    assert status["index"]["documents"] > 0
    assert status["embedding"]["endpoint_configured"] is False

    result = await gateway.service.retrieval_search("订单金额", "token-sales-read")
    hit_ids = [hit["doc_id"] for hit in result["hits"]]
    assert set(hit_ids) == {
        "01JQ0000000000000000000001",
        "01JQ0000000000000000000002",
        "01JQ0000000000000000000003",
    }
    assert result["counts"]["denied_scope"] > 0
    assert all(hit["source_type"] == "business_system" for hit in result["hits"])
    for hit in result["hits"]:
        assert hit["rank"] >= 1
        assert {"keyword_score", "vector_score", "rerank_score"}.issubset(hit)
        assert hit["score"] >= 0

    beta = await gateway.service.retrieval_search("订单", "token-beta")
    assert [hit["doc_id"] for hit in beta["hits"]] == ["01JQ0000000000000000000004"]

    rows = await gateway.service._audit.query(tenant="acme")
    assert any(
        row["tool"] == "retrieval_search" and row["decision"] == "allow"
        for row in rows
    )

    with pytest.raises(PlatformError) as exc:
        await gateway.service.retrieval_search("", "token-sales-read")
    assert exc.value.code == "INVALID_PARAMETER"


async def test_gateway_retrieval_respects_row_policy_prefilter(gateway, tmp_path: Path):
    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    store.replace(
        {"sales:read": {"rows": [{"field": "region", "allowed_values": ["华东区"]}]}}
    )
    gateway.service._permissions._data_policy_store = store

    result = await gateway.service.retrieval_search("订单金额", "token-sales-read")
    assert {hit["doc_id"] for hit in result["hits"]} == {
        "01JQ0000000000000000000001",
        "01JQ0000000000000000000002",
    }
    assert result["counts"]["denied_row"] > 0


async def test_gateway_reindex_and_token_budget_convergence(gateway):
    with pytest.raises(PlatformError) as exc:
        await gateway.service.retrieval_reindex("token-sales-read")
    assert exc.value.code == "PERMISSION_DENIED"

    reindexed = await gateway.service.retrieval_reindex("token-admin")
    assert reindexed["indexed"] == 82
    assert reindexed["index"]["documents"] == 82
    rows = await gateway.service._audit.query(tenant="acme")
    assert any(row["tool"] == "retrieval_reindex" for row in rows)

    counts: list[int] = []
    for budget in (40, 120, 1000):
        package = await gateway.service.search_context(
            "订单金额", "token-sales-read", token_budget=budget
        )
        assert package["budget"]["token_used"] <= package["budget"]["token_limit"]
        counts.append(len(package["facts"]))
    assert counts[0] <= counts[1] <= counts[2]
    assert counts[2] >= 1


async def test_qdrant_adapter_embeds_real_vectors_and_searches_with_filter():
    import core.infra.adapters as adapters_module

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.method == "PUT":
            return httpx.Response(200, json={"result": True})
        if "/points/search" in request.url.path:
            body = json.loads(request.content.decode("utf-8"))
            assert body["filter"]["must"][0]["key"] == "tenant"
            assert body["filter"]["must"][0]["match"]["value"] == "acme"
            event = {
                "event_id": "01JQ0000000000000000000001",
                "source_id": "airbyte:salesforce:orders",
                "source_type": "business_system",
                "event_time": "2026-12-01T10:00:00Z",
                "ingest_time": "2026-12-01T10:00:05Z",
                "entity_ref": {"type": "order", "id": "order-1001"},
                "payload_schema": "urn:schema:order:v1",
                "payload_ref": "s3://demo-bucket/raw/01JQ0000000000000000000001.json",
                "semantic_tags": ["订单", "华东区"],
                "provenance": {
                    "adapter": "airbyte",
                    "connector_version": "2.1.3",
                    "upstream_cursor": "2026-12-01T10:00:00Z",
                },
                "acl": {"tenant": "acme", "scopes": ["sales:read"]},
            }
            return httpx.Response(
                200,
                json={
                    "result": [{
                        "id": "point-1",
                        "score": 0.91,
                        "payload": {
                            "tenant": "acme",
                            "scopes": ["sales:read"],
                            "text": "华东区订单金额",
                            "event": event,
                        },
                    }]
                },
            )
        return httpx.Response(200, json={"result": {"points": []}})

    real_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    original_client = adapters_module.httpx.AsyncClient
    adapters_module.httpx.AsyncClient = patched_client
    try:
        class FakeProducer:
            def __init__(self) -> None:
                self.sent: list[dict] = []

            async def send(self, topic, key=None, value=None):
                self.sent.append({"topic": topic, "key": key, "value": value})

            async def stop(self) -> None:
                return None

        store = KafkaEventStore(
            "kafka://127.0.0.1:9092",
            "domain.events",
            "http://qdrant.local",
            embedding_provider=LocalHashEmbeddingProvider(model="local-hash-v1", dimension=256),
            reranker=LexicalReranker(model="lexical-v1"),
            retrieval_config=load_retrieval_config(),
        )
        store._producer = FakeProducer()
        event = UnifiedEvent(
            event_id="01JQ0000000000000000000002",
            source_id="airbyte:salesforce:orders",
            source_type=SourceType.BUSINESS_SYSTEM,
            event_time=datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc),
            ingest_time=datetime(2026, 12, 1, 11, 0, 5, tzinfo=timezone.utc),
            entity_ref=EntityRef(type="order", id="order-1002"),
            payload_schema="urn:schema:order:v1",
            payload_ref="s3://demo-bucket/raw/order-1002.json",
            semantic_tags=["订单", "华东区"],
            provenance=SourceProvenance(
                adapter="airbyte", connector_version="2.1.3",
                upstream_cursor="2026-12-01T11:00:00Z",
            ),
            acl=ACL(tenant="acme", scopes=["sales:read"]),
        )
        await store.append(event)
        await store.append(event.model_copy(update={"semantic_tags": ["设备", "在线"]}))

        collection_puts = [r for r in captured if r.method == "PUT"]
        assert collection_puts
        assert json.loads(collection_puts[0].content)["vectors"]["size"] == 256

        upserts = [
            json.loads(r.content)["points"][0]
            for r in captured
            if r.method == "POST" and "/points" in r.url.path and "wait=true" in str(r.url)
        ]
        assert len(upserts) == 2
        first_vector = upserts[0]["vector"]
        second_vector = upserts[1]["vector"]
        assert len(first_vector) == 256
        assert any(value != 0.0 for value in first_vector)
        assert first_vector != second_vector
        assert "[0.0]" not in upserts[0].get("vector", "")
        assert upserts[0]["payload"]["tenant"] == "acme"
        assert upserts[0]["payload"]["scopes"] == ["sales:read"]

        results = await store.search(
            tenant="acme", query="华东区订单金额",
            as_of=datetime(2026, 12, 15, tzinfo=timezone.utc), limit=5,
        )
        assert [item.event_id for item in results] == ["01JQ0000000000000000000001"]
        search_requests = [r for r in captured if "/points/search" in r.url.path]
        assert search_requests
        search_body = json.loads(search_requests[0].content)
        assert len(search_body["vector"]) == 256
        assert search_body["vector"] != [0.0]
    finally:
        adapters_module.httpx.AsyncClient = original_client


def test_volume_store_path_validation_and_dedup(tmp_path: Path):
    store = VolumeStore(tmp_path / "volumes")
    with pytest.raises(ValueError):
        normalize_volume_path("../escape.json")
    with pytest.raises(ValueError):
        normalize_volume_path("/abs.json")
    with pytest.raises(ValueError):
        normalize_volume_path("C:/win.json")

    first = store.add_file(
        tenant="acme", volume="media.video.raw", path="frames/a.jsonl",
        content=b'{"a":1}', media_type="application/x-ndjson", metadata={"k": "v"},
        created_by="tester",
    )
    second = store.add_file(
        tenant="acme", volume="media.video.raw", path="frames/b.jsonl",
        content=b'{"a":1}', media_type="application/x-ndjson",
    )
    assert first.sha256 == second.sha256
    assert store.stats(tenant="acme", volume="media.video.raw") == {
        "file_count": 2, "total_bytes": 14,
    }
    assert store.read_file(tenant="acme", volume="media.video.raw", path="frames/a.jsonl") == b'{"a":1}'
    assert store.get_file(tenant="beta", volume="media.video.raw", path="frames/a.jsonl") is None
    assert store.delete_file(tenant="acme", volume="media.video.raw", path="frames/a.jsonl") is True
    assert store.delete_file(tenant="acme", volume="media.video.raw", path="frames/a.jsonl") is False
    # 同 sha256 另一个文件仍被引用时 blob 保留
    assert store.read_file(tenant="acme", volume="media.video.raw", path="frames/b.jsonl") == b'{"a":1}'


async def test_volume_admin_api_acl_ingest_and_video_pipeline(gateway):
    client = TestClient(create_admin_app(gateway))
    admin_headers = {"X-Auth-Token": "token-admin"}
    created = client.post(
        "/api/v1/volumes",
        headers=admin_headers,
        json={
            "namespace": "media.video.raw",
            "owner": "media-team",
            "tags": ["video", "raw"],
            "scopes": ["video:read"],
        },
    )
    assert created.status_code == 201
    assert created.json()["kind"] == "volume"

    records = [
        {
            "event_time": "2026-12-10T10:00:00Z",
            "entity": {"type": "video", "id": "cam-volume"},
            "payload_schema": "urn:schema:video_frame:v1",
            "semantic_tags": ["video", "cam-volume"],
            "payload": {
                "video_ref": "cam-volume",
                "frame_index": 0,
                "width": 640,
                "height": 360,
                "subtitle": "巡检发现设备告警",
                "is_representative": True,
                "is_key_event": True,
                "motion_score": 0.9,
            },
        },
        {
            "event_time": "2026-12-10T10:00:30Z",
            "entity": {"type": "video", "id": "cam-volume"},
            "payload_schema": "urn:schema:video_frame:v1",
            "semantic_tags": ["video", "cam-volume"],
            "payload": {
                "video_ref": "cam-volume",
                "frame_index": 1,
                "width": 640,
                "height": 360,
                "subtitle": "继续巡检",
                "is_representative": True,
                "is_key_event": False,
                "motion_score": 0.1,
            },
        },
    ]
    content = "\n".join(json.dumps(item, ensure_ascii=False) for item in records)
    uploaded = client.post(
        "/api/v1/volumes/media.video.raw/files",
        headers=admin_headers,
        json={
            "path": "frames/day1.jsonl",
            "content": content,
            "media_type": "application/x-ndjson",
            "metadata": {"source_type": "video"},
        },
    )
    assert uploaded.status_code == 201
    assert uploaded.json()["path"] == "frames/day1.jsonl"

    # sales 身份没有 video:read：列表不可见、读取被拒绝并写审计
    sales_headers = {"X-Auth-Token": "token-sales-read"}
    listed = client.get("/api/v1/volumes", headers=sales_headers)
    assert listed.status_code == 200
    assert all(item["full_name"] != "media.video.raw" for item in listed.json())
    denied = client.get(
        "/api/v1/volumes/media.video.raw/files", headers=sales_headers
    )
    assert denied.status_code == 403

    denied_upload = client.post(
        "/api/v1/volumes/media.video.raw/files",
        headers=sales_headers,
        json={"path": "x.jsonl", "content": "{}"},
    )
    assert denied_upload.status_code == 403

    allowed_headers = {"X-Auth-Token": "token-all-scopes"}
    files = client.get(
        "/api/v1/volumes/media.video.raw/files", headers=allowed_headers
    )
    assert files.status_code == 200
    assert [item["path"] for item in files.json()] == ["frames/day1.jsonl"]

    ingested = client.post(
        "/api/v1/volumes/media.video.raw/files/frames/day1.jsonl/ingest",
        headers=admin_headers,
        json={},
    )
    assert ingested.status_code == 200
    assert ingested.json()["ingested"] == 2
    assert ingested.json()["source_type"] == "video"

    # 通过网关搜索与 describe_video 真正读到 Volume 摄入的事件
    search = await gateway.service.search_context("巡检", "token-all-scopes")
    assert search["facts"]
    video = await gateway.service.describe_video("cam-volume", "token-all-scopes")
    subtitles = [item["text"] for item in video["content"]["subtitles"]]
    assert "巡检发现设备告警" in subtitles
    assert video["content"]["backend"] == "baseline_offline"

    # 越权 scope 不能检索到 volume 事件
    sales_search = await gateway.service.retrieval_search("巡检", "token-sales-read")
    assert sales_search["hits"] == []

    audit_rows = await gateway.service._audit.query(tenant="acme")
    tools = {row["tool"] for row in audit_rows}
    assert {
        "volume_register", "volume_upload", "volume_ingest", "volume_list"
    }.issubset(tools)
    assert any(
        row["tool"] in {"volume_read", "volume_list"}
        and row["decision"] == "deny"
        for row in audit_rows
    )

    removed = client.delete(
        "/api/v1/volumes/media.video.raw/files/frames/day1.jsonl",
        headers=admin_headers,
    )
    assert removed.status_code == 204
    assert client.get(
        "/api/v1/volumes/media.video.raw/files", headers=allowed_headers
    ).json() == []


async def test_local_media_backends_fail_closed_when_artifacts_missing():
    from core.compression.computer_use import TrajectoryCompressor
    from core.compression.video import VideoCompressor
    from core.semantic_layer.payload_store import InMemoryPayloadStore

    store = InMemoryPayloadStore()
    with pytest.raises(PlatformError) as exc:
        await VideoCompressor(store, use_local_vus=True).compress([], "intent", 100)
    assert exc.value.code == "VUS_UNAVAILABLE"

    with pytest.raises(PlatformError) as exc:
        TrajectoryCompressor._validate_with_opencua([])
    assert exc.value.code == "OPENCUA_UNAVAILABLE"


async def test_admin_retrieval_endpoints(tmp_path: Path):
    gateway = await bootstrap_gateway()
    try:
        client = TestClient(create_admin_app(gateway))
        status = client.get(
            "/api/v1/retrieval/status", headers={"X-Auth-Token": "token-sales-read"}
        )
        assert status.status_code == 200
        body = status.json()
        assert body["embedding"]["provider"] == "local_hash"
        assert body["index"]["documents"] > 0
        assert body["permission_prefilter"].startswith("tenant+scopes")

        searched = client.post(
            "/api/v1/retrieval/search",
            headers={"X-Auth-Token": "token-sales-read"},
            json={"query": "订单金额", "limit": 2},
        )
        assert searched.status_code == 200
        hits = searched.json()["hits"]
        assert len(hits) == 2
        assert all(hit["doc_id"].startswith("01JQ0") for hit in hits)

        unauth = client.get("/api/v1/retrieval/status")
        assert unauth.status_code == 401

        forbidden_reindex = client.post(
            "/api/v1/retrieval/reindex",
            headers={"X-Auth-Token": "token-sales-read"},
        )
        assert forbidden_reindex.status_code == 403
        reindexed = client.post(
            "/api/v1/retrieval/reindex", headers={"X-Auth-Token": "token-admin"}
        )
        assert reindexed.status_code == 200
        assert reindexed.json()["indexed"] == 82

        bad = client.post(
            "/api/v1/retrieval/search",
            headers={"X-Auth-Token": "token-sales-read"},
            json={"query": ""},
        )
        assert bad.status_code == 400
    finally:
        await gateway.service._audit.close()
