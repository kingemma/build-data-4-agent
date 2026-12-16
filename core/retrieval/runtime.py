"""按环境装配检索运行时（provider + 配置 + 向量索引），供网关与生产适配器共用。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from core.infra import env_keys
from core.infra.paths import default_data_dir
from core.retrieval.config import load_retrieval_config
from core.retrieval.hybrid import HybridRetriever
from core.retrieval.index import VectorIndexStore
from core.retrieval.models import RetrievalConfig
from core.retrieval.providers import (
    EmbeddingProvider,
    Reranker,
    build_embedding_provider,
    build_reranker,
)


@dataclass(frozen=True)
class RetrievalRuntime:
    config: RetrievalConfig
    embedding_provider: EmbeddingProvider
    reranker: Reranker

    def describe(self) -> dict[str, Any]:
        return {
            "config_version": self.config.version,
            "embedding": self.embedding_provider.describe(),
            "rerank": self.reranker.describe(),
            "hybrid": self.config.hybrid.model_dump(mode="json"),
        }


def build_retrieval_runtime(
    config: RetrievalConfig | None = None,
    *,
    embedding_url: str | None = None,
    embedding_model: str | None = None,
    embedding_api_key: str | None = None,
    rerank_url: str | None = None,
    rerank_model: str | None = None,
    rerank_api_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> RetrievalRuntime:
    """端点 URL 一旦配置即生效（覆盖 YAML 中 provider 字段）；provider=http 缺 URL 时 fail-closed。"""
    base = config or load_retrieval_config()
    embedding_provider = build_embedding_provider(
        base.embedding,
        endpoint=embedding_url,
        model=(embedding_model or None),
        api_key=embedding_api_key,
        transport=transport,
    )
    reranker = build_reranker(
        base.rerank,
        endpoint=rerank_url,
        model=(rerank_model or None),
        api_key=rerank_api_key,
        transport=transport,
    )
    effective = base.model_copy(
        update={
            "embedding": base.embedding.model_copy(
                update={
                    "provider": embedding_provider.describe()["provider"],
                    "model": embedding_provider.model,
                    "dimension": int(
                        embedding_provider.describe().get("dimension") or base.embedding.dimension
                    )
                    or base.embedding.dimension,
                }
            ),
            "rerank": base.rerank.model_copy(
                update={
                    "provider": reranker.describe()["provider"],
                    "model": reranker.model,
                }
            ),
        }
    )
    return RetrievalRuntime(
        config=effective,
        embedding_provider=embedding_provider,
        reranker=reranker,
    )


def retrieval_runtime_from_env(
    *, transport: httpx.AsyncBaseTransport | None = None
) -> RetrievalRuntime:
    return build_retrieval_runtime(
        load_retrieval_config(),
        embedding_url=os.getenv(env_keys.EMBEDDING_URL),
        embedding_model=os.getenv(env_keys.EMBEDDING_MODEL),
        embedding_api_key=os.getenv(env_keys.EMBEDDING_API_KEY),
        rerank_url=os.getenv(env_keys.RERANK_URL),
        rerank_model=os.getenv(env_keys.RERANK_MODEL),
        rerank_api_key=os.getenv(env_keys.RERANK_API_KEY),
        transport=transport,
    )


def build_hybrid_retriever(
    runtime: RetrievalRuntime | None = None,
    *,
    index_path: str | Path | None = None,
) -> HybridRetriever:
    resolved = runtime or retrieval_runtime_from_env()
    path = Path(index_path) if index_path else default_data_dir() / "retrieval_index.db"
    return HybridRetriever(
        config=resolved.config,
        embedding_provider=resolved.embedding_provider,
        reranker=resolved.reranker,
        index=VectorIndexStore(path),
    )


def retrieval_runtime_from_config(config: Any) -> RetrievalRuntime:
    """从 RuntimeConfig 装配检索运行时；API Key 只从环境变量读取，不进入配置快照。"""
    return build_retrieval_runtime(
        load_retrieval_config(),
        embedding_url=getattr(config, "embedding_url", None),
        embedding_model=getattr(config, "embedding_model", None),
        embedding_api_key=os.getenv(env_keys.EMBEDDING_API_KEY),
        rerank_url=getattr(config, "rerank_url", None),
        rerank_model=getattr(config, "rerank_model", None),
        rerank_api_key=os.getenv(env_keys.RERANK_API_KEY),
    )
