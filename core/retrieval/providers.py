"""Embedding / Rerank provider：可配置 HTTP 端点 + 离线确定性基线。

- local_hash：特征哈希向量（CJK 字/二元/三元组 + ASCII 词），L2 归一化，确定性可复现；
  仅作未配置模型端点时的框架基线，不代表语义模型质量。
- lexical：词面覆盖 + 术语命中 + 短语命中重排，确定性。
- http：OpenAI 兼容 /v1/embeddings 与 llama.cpp/通用 /rerank 端点；失败 fail-closed。
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Sequence

import httpx

from core.errors import ComponentUnavailableError, PlatformError
from core.retrieval.models import EmbeddingSettings, RerankSettings

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_WORD = re.compile(r"[a-z0-9_]+")


def lexical_tokens(text: str) -> set[str]:
    lowered = text.lower()
    tokens: set[str] = {word for word in _ASCII_WORD.findall(lowered) if word}
    for run in _CJK_RUN.findall(lowered):
        tokens.update(run)
        for size in (2, 3):
            for index in range(len(run) - size + 1):
                tokens.add(run[index : index + size])
    return tokens


def lexical_similarity(query: str, text: str) -> float:
    """确定性词面相关度，范围 [0,1]。

    包含 CJK 二元/三元组或 ASCII 词等显著词项时，至少命中一个显著词项才算相关，
    避免仅共享「区」「单」等单字导致无关文档被召回。
    """
    q_norm = query.strip().lower()
    if not q_norm:
        return 0.0
    query_tokens = lexical_tokens(q_norm)
    if not query_tokens:
        return 0.0
    document = text.lower()
    doc_tokens = lexical_tokens(document)
    significant = [
        token
        for token in query_tokens
        if len(token) >= 2 or _ASCII_WORD.fullmatch(token)
    ]
    if significant and not any(token in document for token in significant):
        return 0.0
    overlap = len(query_tokens & doc_tokens) / len(query_tokens)
    term_hits = (
        sum(1 for token in significant if token in document) / len(significant)
        if significant
        else 0.0
    )
    phrase = 1.0 if q_norm in document else 0.0
    score = 0.45 * overlap + 0.35 * term_hits + 0.20 * phrase
    return round(min(1.0, max(0.0, score)), 6)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


class EmbeddingProvider(Protocol):
    model: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...

    def describe(self) -> dict[str, object]: ...


class Reranker(Protocol):
    model: str

    async def rerank(self, query: str, documents: list[str]) -> list[float]: ...

    def describe(self) -> dict[str, object]: ...


class LocalHashEmbeddingProvider:
    """离线确定性特征哈希向量；输出 L2 归一化稠密向量，不是占位常量。"""

    provider_name = "local_hash"

    def __init__(self, *, model: str, dimension: int) -> None:
        if dimension < 8:
            raise ValueError("向量维度至少为 8")
        self.model = model
        self.dimension = dimension

    def _features(self, text: str) -> dict[str, float]:
        lowered = text.lower()
        features: dict[str, float] = {}
        for word in _ASCII_WORD.findall(lowered):
            features[f"w:{word}"] = features.get(f"w:{word}", 0.0) + 1.0
        for run in _CJK_RUN.findall(lowered):
            for char in run:
                key = f"c:{char}"
                features[key] = features.get(key, 0.0) + 0.5
            for size, weight in ((2, 1.0), (3, 1.0)):
                for index in range(len(run) - size + 1):
                    key = f"{size}:{run[index : index + size]}"
                    features[key] = features.get(key, 0.0) + weight
        return features

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for feature, weight in self._features(text).items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * (1.0 + math.log1p(weight))
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            return vector
        return [value / norm for value in vector]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def describe(self) -> dict[str, object]:
        return {
            "provider": self.provider_name,
            "model": self.model,
            "dimension": self.dimension,
            "endpoint_configured": False,
        }


class HttpEmbeddingProvider:
    """OpenAI 兼容 /v1/embeddings 客户端；不可用时 fail-closed。"""

    provider_name = "http"

    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        dimension: int = 0,
        api_key: str | None = None,
        timeout_seconds: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not endpoint.strip():
            raise ComponentUnavailableError("embedding 端点未配置")
        self.endpoint = endpoint.strip()
        self.model = model
        self.dimension = dimension
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    self.endpoint,
                    headers=self._headers(),
                    json={"model": self.model, "input": texts},
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PlatformError(
                f"embedding 端点调用失败: {exc}", code="EMBEDDING_UNAVAILABLE"
            ) from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list) or len(data) != len(texts):
            raise PlatformError(
                "embedding 端点返回的向量数量与输入不一致",
                code="EMBEDDING_INVALID_RESPONSE",
            )
        ordered = sorted(
            data, key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0
        )
        vectors: list[list[float]] = []
        for item in ordered:
            embedding = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(embedding, list) or not embedding:
                raise PlatformError(
                    "embedding 端点返回格式无效", code="EMBEDDING_INVALID_RESPONSE"
                )
            vectors.append([float(value) for value in embedding])
        dimensions = {len(vector) for vector in vectors}
        if len(dimensions) != 1:
            raise PlatformError(
                "embedding 端点返回的向量维度不一致",
                code="EMBEDDING_INVALID_RESPONSE",
            )
        dimension = next(iter(dimensions))
        if self.dimension == 0:
            self.dimension = dimension
        elif self.dimension != dimension:
            raise PlatformError(
                f"embedding 维度变化: 期望 {self.dimension} 实际 {dimension}",
                code="EMBEDDING_INVALID_RESPONSE",
            )
        return vectors

    def describe(self) -> dict[str, object]:
        return {
            "provider": self.provider_name,
            "model": self.model,
            "dimension": self.dimension,
            "endpoint_configured": True,
            "endpoint": self.endpoint,
        }


class LexicalReranker:
    provider_name = "lexical"

    def __init__(self, *, model: str) -> None:
        self.model = model

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        return [lexical_similarity(query, document) for document in documents]

    def describe(self) -> dict[str, object]:
        return {
            "provider": self.provider_name,
            "model": self.model,
            "endpoint_configured": False,
        }


class HttpReranker:
    """通用 rerank 端点（llama.cpp /rerank 风格：results[].index/relevance_score）。"""

    provider_name = "http"

    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        api_key: str | None = None,
        timeout_seconds: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not endpoint.strip():
            raise ComponentUnavailableError("rerank 端点未配置")
        self.endpoint = endpoint.strip()
        self.model = model
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    self.endpoint,
                    headers=self._headers(),
                    json={
                        "model": self.model,
                        "query": query,
                        "documents": documents,
                    },
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PlatformError(
                f"rerank 端点调用失败: {exc}", code="RERANK_UNAVAILABLE"
            ) from exc
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise PlatformError(
                "rerank 端点返回格式无效: 缺少 results", code="RERANK_INVALID_RESPONSE"
            )
        by_index: dict[int, float] = {}
        for item in results:
            if not isinstance(item, dict) or "index" not in item:
                continue
            index = int(item["index"])
            score = item.get("relevance_score", item.get("score", 0.0))
            by_index[index] = float(score)
        if len(by_index) != len(documents):
            raise PlatformError(
                "rerank 端点返回的索引不完整", code="RERANK_INVALID_RESPONSE"
            )
        raw = [by_index[index] for index in range(len(documents))]
        if all(0.0 <= score <= 1.0 for score in raw):
            return raw
        minimum, maximum = min(raw), max(raw)
        if maximum == minimum:
            return [1.0 if score > 0 else 0.0 for score in raw]
        return [(score - minimum) / (maximum - minimum) for score in raw]

    def describe(self) -> dict[str, object]:
        return {
            "provider": self.provider_name,
            "model": self.model,
            "endpoint_configured": True,
            "endpoint": self.endpoint,
        }


def build_embedding_provider(
    settings: EmbeddingSettings,
    *,
    endpoint: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> EmbeddingProvider:
    effective_endpoint = (endpoint or "").strip()
    if effective_endpoint:
        return HttpEmbeddingProvider(
            endpoint=effective_endpoint,
            model=model or settings.model,
            dimension=0,
            api_key=api_key,
            timeout_seconds=settings.timeout_seconds,
            transport=transport,
        )
    if settings.provider == "http":
        raise ComponentUnavailableError(
            "embedding provider=http 但未配置 PLATFORM_EMBEDDING_URL"
        )
    return LocalHashEmbeddingProvider(
        model=model or settings.model, dimension=settings.dimension
    )


def build_reranker(
    settings: RerankSettings,
    *,
    endpoint: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Reranker:
    effective_endpoint = (endpoint or "").strip()
    if effective_endpoint:
        return HttpReranker(
            endpoint=effective_endpoint,
            model=model or settings.model,
            api_key=api_key,
            timeout_seconds=settings.timeout_seconds,
            transport=transport,
        )
    if settings.provider == "http":
        raise ComponentUnavailableError(
            "rerank provider=http 但未配置 PLATFORM_RERANK_URL"
        )
    return LexicalReranker(model=model or settings.model)
