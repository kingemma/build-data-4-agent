"""Graphiti 生产客户端工厂：由运行时配置构造外部图服务客户端。"""

from __future__ import annotations

from core.errors import ComponentUnavailableError
from core.temporal_memory.graphiti import GraphitiTemporalMemory


def build_graphiti_memory(uri: str | None) -> GraphitiTemporalMemory:
    """按 URI 构造生产 Graphiti 实例；缺少配置或 SDK 时 fail-closed。"""
    if not uri:
        raise ComponentUnavailableError("生产环境缺少 PLATFORM_GRAPHITI_URL")
    try:
        from graphiti_core import Graphiti
    except ImportError as exc:
        raise ComponentUnavailableError(f"生产环境缺少 graphiti_core: {exc}") from exc
    return GraphitiTemporalMemory(Graphiti(uri=uri))
