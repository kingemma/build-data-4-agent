"""M0 DoD 执行器。用法：uv run python evaluations/runners/check_m0.py"""

from __future__ import annotations

import asyncio
import sys

from core.context_gateway import bootstrap_gateway
from core.errors import PermissionDeniedError, PlatformError


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    isolate_runtime("m0")
    gateway = await bootstrap_gateway()
    service = gateway.service
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    package = await service.search_context("订单", "token-sales-read")
    check(
        "M0-DoD-1 Agent 通过 search_context 查到 CRM 订单",
        bool(package["facts"]),
        f"facts={len(package['facts'])}",
    )
    check(
        "M0-DoD-2 每条 fact 都有 provenance",
        all(fact["provenance"] for fact in package["facts"]),
    )

    denied_audited = False
    try:
        await service.search_context("订单", "token-no-scope")
    except PermissionDeniedError as exc:
        rows = await service._audit.query()
        denied_audited = any(
            row["decision"] == "deny" and row["tool"] == "search_context" for row in rows
        )
        check("M0-DoD-3 未授权 scope 被拒绝且留审计", denied_audited, exc.code)
    else:
        check("M0-DoD-3 未授权 scope 被拒绝且留审计", False, "未抛出异常")

    tools = gateway.service._permissions.tool_names
    forbidden = {"execute_sql", "run_shell", "http_request", "register_tool"}
    check(
        "M0-DoD-4 不存在 execute_sql 等通用工具",
        forbidden.isdisjoint(tools),
        f"tools={sorted(tools)}",
    )

    beta = await service.search_context("订单", "token-beta")
    check(
        "M0-附加 tenant 强制隔离",
        all(fact["provenance"][0] == "01JQ0000000000000000000004" for fact in beta["facts"]),
    )

    from core.governance.evaluation_metrics import MetricObservation

    service._metrics.record(
        MetricObservation(
            name="business_qa_accuracy", milestone="M0",
            value=1.0 if all(ok for _, ok, _ in results) else 0.0,
        )
    )
    service._metrics.record(
        MetricObservation(
            name="permission_block_rate", milestone="M0",
            value=1.0 if results[2][1] else 0.0,
        )
    )

    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
