"""查询 AST 安全护栏：强制 LIMIT 存在且不超过上限，限制 join/filter/节点总数。"""

from __future__ import annotations

from typing import Any

from core.errors import PlatformError

AST_MAX_LIMIT = 1000
AST_MAX_JOINS = 5
AST_MAX_FILTERS = 20
AST_MAX_NODES = 50


def enforce_ast_limits(
    ast: Any,
    *,
    max_limit: int = AST_MAX_LIMIT,
    max_joins: int = AST_MAX_JOINS,
    max_filters: int = AST_MAX_FILTERS,
    max_nodes: int = AST_MAX_NODES,
) -> dict[str, int]:
    """校验 QueryAST：必须有且仅有一个 LIMIT 且为末节点，参数在 (0, max_limit]。"""
    nodes = list(getattr(ast, "nodes", []) or [])
    parameters = dict(getattr(ast, "parameters", {}) or {})
    if len(nodes) > max_nodes:
        raise PlatformError(
            f"查询 AST 节点数 {len(nodes)} 超过上限 {max_nodes}",
            code="AST_COMPLEXITY_EXCEEDED",
        )
    limit_nodes = [node for node in nodes if getattr(node, "kind", "") == "limit"]
    if not limit_nodes:
        raise PlatformError("查询缺少 LIMIT 节点，拒绝执行", code="AST_LIMIT_REQUIRED")
    if len(limit_nodes) > 1:
        raise PlatformError("查询包含多个 LIMIT 节点，拒绝执行", code="AST_LIMIT_INVALID")
    if nodes[-1] is not limit_nodes[0]:
        raise PlatformError("LIMIT 节点必须位于查询末尾", code="AST_LIMIT_INVALID")
    parameter_name = str(getattr(limit_nodes[0], "value_param", "") or "")
    if not parameter_name or parameter_name not in parameters:
        raise PlatformError(
            "LIMIT 节点引用的参数缺失", code="AST_LIMIT_INVALID"
        )
    raw_limit = parameters[parameter_name]
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise PlatformError("LIMIT 参数必须为整数", code="AST_LIMIT_INVALID")
    if raw_limit <= 0:
        raise PlatformError("LIMIT 参数必须为正整数", code="AST_LIMIT_INVALID")
    if raw_limit > max_limit:
        raise PlatformError(
            f"LIMIT {raw_limit} 超过上限 {max_limit}", code="AST_LIMIT_EXCEEDED"
        )
    join_count = sum(1 for node in nodes if getattr(node, "kind", "") == "join")
    filter_count = sum(1 for node in nodes if getattr(node, "kind", "") == "filter")
    if join_count > max_joins:
        raise PlatformError(
            f"join 数量 {join_count} 超过上限 {max_joins}",
            code="AST_COMPLEXITY_EXCEEDED",
        )
    if filter_count > max_filters:
        raise PlatformError(
            f"filter 数量 {filter_count} 超过上限 {max_filters}",
            code="AST_COMPLEXITY_EXCEEDED",
        )
    return {
        "limit": raw_limit,
        "joins": join_count,
        "filters": filter_count,
        "nodes": len(nodes),
    }
