"""阶段 3：真实检索框架（embedding/rerank 端点 + 混合检索 + 权限前置过滤）。"""

from core.retrieval.config import RETRIEVAL_CONFIG_PATH, load_retrieval_config, save_retrieval_config
from core.retrieval.hybrid import HybridRetriever
from core.retrieval.index import VectorIndexStore
from core.retrieval.models import (
    EmbeddingSettings,
    HybridSettings,
    RerankSettings,
    RetrievalConfig,
    RetrievalDocument,
    RetrievalHit,
)
from core.retrieval.providers import (
    HttpEmbeddingProvider,
    HttpReranker,
    LexicalReranker,
    LocalHashEmbeddingProvider,
)

__all__ = [
    "EmbeddingSettings",
    "HttpEmbeddingProvider",
    "HttpReranker",
    "HybridRetriever",
    "HybridSettings",
    "LexicalReranker",
    "LocalHashEmbeddingProvider",
    "RerankSettings",
    "RetrievalConfig",
    "RetrievalDocument",
    "RetrievalHit",
    "RETRIEVAL_CONFIG_PATH",
    "VectorIndexStore",
    "load_retrieval_config",
    "save_retrieval_config",
]
