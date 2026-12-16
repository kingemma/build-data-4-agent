"""混合检索：tenant+ACL 前置过滤 → 关键词/向量融合 → rerank → 预算内收敛。"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Sequence

from core.retrieval.index import VectorIndexStore
from core.retrieval.models import RetrievalConfig, RetrievalDocument, RetrievalHit
from core.retrieval.providers import (
    EmbeddingProvider,
    Reranker,
    cosine_similarity,
    lexical_similarity,
)


class HybridRetriever:
    def __init__(
        self,
        *,
        config: RetrievalConfig,
        embedding_provider: EmbeddingProvider,
        reranker: Reranker,
        index: VectorIndexStore,
    ) -> None:
        self._config = config
        self._embedding = embedding_provider
        self._reranker = reranker
        self._index = index

    @property
    def config(self) -> RetrievalConfig:
        return self._config

    @property
    def index(self) -> VectorIndexStore:
        return self._index

    @property
    def embedding_provider(self) -> EmbeddingProvider:
        return self._embedding

    @property
    def reranker(self) -> Reranker:
        return self._reranker

    async def embed_query(self, query: str) -> list[float]:
        vectors = await self._embedding.embed([query])
        return vectors[0] if vectors else []

    async def index_documents(
        self, tenant: str, documents: list[RetrievalDocument]
    ) -> int:
        if not documents:
            return 0
        vectors = await self._embedding.embed([document.text for document in documents])
        return self._index.upsert(
            tenant, documents, vectors, model=self._embedding.model
        )

    async def _vectors_for(
        self, tenant: str, documents: list[RetrievalDocument]
    ) -> dict[str, list[float]]:
        ids = [document.doc_id for document in documents]
        stored = self._index.get_vectors(tenant, ids, model=self._embedding.model)
        expected = None
        if stored:
            expected = next(iter(stored.values()))
        missing = [
            document
            for document in documents
            if document.doc_id not in stored
            or (
                expected is not None
                and len(stored[document.doc_id]) != len(expected)
            )
        ]
        if missing:
            fresh = await self._embedding.embed([document.text for document in missing])
            self._index.upsert(
                tenant, missing, fresh, model=self._embedding.model
            )
            for document, vector in zip(missing, fresh):
                stored[document.doc_id] = vector
        return stored

    @staticmethod
    def _prefilter(
        documents: Sequence[RetrievalDocument],
        *,
        tenant: str,
        allowed_scopes: set[str] | frozenset[str],
        as_of: datetime | None,
    ) -> list[RetrievalDocument]:
        """评分前强制过滤：跨租户 / 越权 scope / 晚于 as_of 的文档绝不进入排序与重排。"""
        scope_set = set(allowed_scopes)
        filtered: list[RetrievalDocument] = []
        for document in documents:
            if document.tenant != tenant:
                continue
            if not set(document.scopes).issubset(scope_set):
                continue
            if as_of is not None and document.event_time is not None:
                if document.event_time > as_of:
                    continue
            filtered.append(document)
        return filtered

    async def rank_documents(
        self,
        query: str,
        documents: Sequence[RetrievalDocument],
        *,
        tenant: str,
        allowed_scopes: set[str] | frozenset[str],
        as_of: datetime | None = None,
        limit: int | None = None,
    ) -> list[RetrievalHit]:
        candidates_pool = self._prefilter(
            documents, tenant=tenant, allowed_scopes=allowed_scopes, as_of=as_of
        )
        if not candidates_pool:
            return []
        settings = self._config.hybrid
        query_text = query.strip()
        query_vector = await self.embed_query(query_text) if query_text else []
        vectors = await self._vectors_for(tenant, candidates_pool)
        # 离线特征哈希基线不做纯向量召回（哈希碰撞会引入词面无关文档）；
        # 配置真实 embedding 端点后才启用语义向量召回，词面命中始终可召回。
        vector_only_recall = bool(
            self._embedding.describe().get("endpoint_configured")
        )
        preliminary: list[dict[str, Any]] = []
        for document in candidates_pool:
            keyword = lexical_similarity(query_text, document.text) if query_text else 0.0
            vector = (
                max(0.0, cosine_similarity(query_vector, vectors.get(document.doc_id, [])))
                if query_vector
                else 0.0
            )
            if query_text and keyword <= 0.0 and not (
                vector_only_recall and vector >= settings.min_vector_score
            ):
                continue
            denominator = max(settings.keyword_weight + settings.vector_weight, 1e-9)
            pre_score = (
                keyword * settings.keyword_weight + vector * settings.vector_weight
            ) / denominator
            preliminary.append(
                {
                    "document": document,
                    "keyword": keyword,
                    "vector": vector,
                    "pre": pre_score,
                    "event_ts": (
                        document.event_time.timestamp()
                        if document.event_time is not None
                        else 0.0
                    ),
                }
            )
        if not preliminary:
            return []
        preliminary.sort(
            key=lambda item: (-item["pre"], -item["event_ts"], item["document"].doc_id)
        )
        candidates = preliminary[: settings.candidate_k]
        rerank_scores: list[float] = [0.0] * len(candidates)
        if query_text and settings.rerank_weight > 0:
            rerank_scores = await self._reranker.rerank(
                query_text, [item["document"].text for item in candidates]
            )
        total_weight = max(
            settings.keyword_weight
            + settings.vector_weight
            + (settings.rerank_weight if query_text else 0.0),
            1e-9,
        )
        scored: list[tuple[float, dict[str, Any], float]] = []
        for item, rerank in zip(candidates, rerank_scores):
            rerank_value = float(rerank) if query_text else 0.0
            final = (
                item["keyword"] * settings.keyword_weight
                + item["vector"] * settings.vector_weight
                + rerank_value * settings.rerank_weight
            ) / total_weight
            scored.append((round(final, 6), item, rerank_value))
        scored.sort(
            key=lambda triple: (
                -triple[0],
                -triple[1]["event_ts"],
                triple[1]["document"].doc_id,
            )
        )
        effective_limit = limit if limit is not None else settings.top_k
        hits: list[RetrievalHit] = []
        for rank, (final, item, rerank_value) in enumerate(
            scored[: max(1, effective_limit)], start=1
        ):
            document: RetrievalDocument = item["document"]
            hits.append(
                RetrievalHit(
                    rank=rank,
                    doc_id=document.doc_id,
                    tenant=document.tenant,
                    score=final,
                    keyword_score=round(item["keyword"], 6),
                    vector_score=round(item["vector"], 6),
                    rerank_score=round(rerank_value, 6),
                    source_id=document.source_id,
                    source_type=document.source_type,
                    entity_type=document.entity_type,
                    entity_id=document.entity_id,
                    semantic_tags=list(document.semantic_tags),
                    event_time=document.event_time,
                    payload_ref=document.payload_ref,
                    payload_schema=document.payload_schema,
                )
            )
        return hits

    async def search_index(
        self,
        query: str,
        *,
        tenant: str,
        allowed_scopes: set[str] | frozenset[str],
        as_of: datetime | None = None,
        limit: int | None = None,
    ) -> list[RetrievalHit]:
        documents = self._index.fetch_candidates(
            tenant=tenant, allowed_scopes=allowed_scopes, as_of=as_of
        )
        return await self.rank_documents(
            query,
            documents,
            tenant=tenant,
            allowed_scopes=allowed_scopes,
            as_of=as_of,
            limit=limit,
        )

    def describe(self) -> dict[str, Any]:
        return {
            "config_version": self._config.version,
            "embedding": self._embedding.describe(),
            "rerank": self._reranker.describe(),
            "hybrid": self._config.hybrid.model_dump(mode="json"),
        }

    def status(self, tenant: str | None = None) -> dict[str, Any]:
        return {
            **self.describe(),
            "index": self._index.stats(tenant=tenant),
            "quality_note": (
                "未配置模型端点时使用离线确定性基线（特征哈希向量 + 词面重排），"
                "仅用于框架与权限过滤验证，不代表语义检索质量"
                if not self._embedding.describe().get("endpoint_configured")
                else "已配置外部模型端点"
            ),
        }
