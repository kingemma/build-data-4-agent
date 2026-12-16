"""管线依赖拓扑：跨管线 DAG 排序、依赖闭包与环检测。"""

from __future__ import annotations

from collections import deque

from core.errors import PlatformError
from core.pipeline.models import PipelineDocument, PipelineDefinition


def build_dependency_map(document: PipelineDocument) -> dict[str, list[str]]:
    return {
        pipeline.pipeline_id: list(pipeline.depends_on)
        for pipeline in document.pipelines
    }


def dependency_closure(document: PipelineDocument, requested: list[str]) -> list[str]:
    """返回包含 requested 及其全部上游依赖的拓扑序列表；不存在的管线 fail-closed。"""
    definitions = {pipeline.pipeline_id: pipeline for pipeline in document.pipelines}
    for pipeline_id in requested:
        if pipeline_id not in definitions:
            raise PlatformError(
                f"管线不存在: {pipeline_id}", code="PIPELINE_NOT_FOUND"
            )
    selected: set[str] = set()
    stack = list(requested)
    while stack:
        current = stack.pop()
        if current in selected:
            continue
        selected.add(current)
        for dependency in definitions[current].depends_on:
            if dependency not in definitions:
                raise PlatformError(
                    f"管线 {current} 依赖不存在的管线: {dependency}",
                    code="PIPELINE_DAG_INVALID",
                )
            if dependency not in selected:
                stack.append(dependency)
    return topological_order(
        [definitions[pipeline_id] for pipeline_id in selected]
    )


def topological_order(pipelines: list[PipelineDefinition]) -> list[str]:
    by_id = {pipeline.pipeline_id: pipeline for pipeline in pipelines}
    indegree: dict[str, int] = {pipeline_id: 0 for pipeline_id in by_id}
    dependents: dict[str, list[str]] = {pipeline_id: [] for pipeline_id in by_id}
    for pipeline in pipelines:
        for dependency in pipeline.depends_on:
            if dependency not in by_id:
                raise PlatformError(
                    f"管线 {pipeline.pipeline_id} 依赖不存在的管线: {dependency}",
                    code="PIPELINE_DAG_INVALID",
                )
            indegree[pipeline.pipeline_id] += 1
            dependents[dependency].append(pipeline.pipeline_id)
    queue: deque[str] = deque(
        sorted(pipeline_id for pipeline_id, degree in indegree.items() if degree == 0)
    )
    ordered: list[str] = []
    while queue:
        current = queue.popleft()
        ordered.append(current)
        for dependent in sorted(dependents[current]):
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                queue.append(dependent)
    if len(ordered) != len(by_id):
        raise PlatformError("管线依赖存在环，拒绝执行", code="PIPELINE_DAG_INVALID")
    return ordered
