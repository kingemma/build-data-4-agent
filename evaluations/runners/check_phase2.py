"""Phase 2 能力评测执行器：数据集驱动校验本体消歧、确定性编译、AST、受控执行、回放与版本化。"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.context_gateway import bootstrap_gateway
from core.errors import AmbiguousQueryError, ContractViolationError, PlatformError
from core.semantic_layer import SemanticCompiler, SemanticRepository
from core.semantic_layer.repository import SEMANTICS_DIR

DATASET_PATH = Path(__file__).resolve().parent.parent / "datasets" / "phase2_cases.json"


def _load_dataset() -> dict[str, Any]:
    with DATASET_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    isolate_runtime("phase2")
    dataset = _load_dataset()
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    repository = SemanticRepository()
    compiler = SemanticCompiler(repository)
    as_of = datetime(2026, 12, 15, tzinfo=timezone.utc)

    check(
        "P2-本体模型 实体/属性/关系/规则/动作与指标 URN 打通",
        len(repository.ontology.entities) == 2
        and all(entity.attributes and entity.metric_urns for entity in repository.ontology.entities)
        and bool(repository.ontology.relations)
        and {rule.kind for rule in repository.ontology.rules} == {"disambiguation", "validation"}
        and len(repository.ontology.actions) >= 3
        and all(
            urn in {metric.metric_urn for metric in repository.all_metrics}
            for entity in repository.ontology.entities
            for urn in entity.metric_urns
        ),
        f"entities={len(repository.ontology.entities)}, rules={len(repository.ontology.rules)}",
    )

    for case in dataset["disambiguation_cases"]:
        plan = compiler.compile(case["query"], as_of=as_of)
        check(
            f"P2-本体消歧 {case['query']}",
            plan.metric_urn == case["expected_metric"],
            f"metric={plan.metric_urn}",
        )

    ambiguous_case = dataset["ambiguous_case"]
    ambiguous_ok = False
    ambiguous_detail = ""
    try:
        compiler.compile(ambiguous_case["query"], as_of=as_of)
    except AmbiguousQueryError as exc:
        ambiguous_ok = sorted(exc.candidates) == sorted(
            ambiguous_case["expected_candidates"]
        )
        ambiguous_detail = f"candidates={exc.candidates}"
    check("P2-歧义查询 fail-closed 返回候选", ambiguous_ok, ambiguous_detail)

    determinism_case = dataset["determinism_case"]
    fixed_as_of = datetime.fromisoformat(
        determinism_case["as_of"].replace("Z", "+00:00")
    )
    plan_a = compiler.compile(determinism_case["query"], as_of=fixed_as_of)
    plan_b = compiler.compile(determinism_case["query"], as_of=fixed_as_of)
    param_node = next(node for node in plan_a.ast.nodes if node.kind == "filter") if plan_a.filters else None
    check(
        "P2-确定性编译 同一输入产出同一计划哈希与动作",
        plan_a.plan_id == plan_b.plan_id
        and plan_a.plan_hash == plan_b.plan_hash
        and plan_a.action["operation"] == determinism_case["expected_action"]
        and plan_a.explanation
        and all(item.passed for item in plan_a.validations)
        and (param_node is None or param_node.value_param in plan_a.ast.parameters),
        f"plan={plan_a.plan_id}, action={plan_a.action['operation']}",
    )

    failure_case = dataset["validation_failure_case"]
    failure_code = ""
    try:
        compiler.compile(
            failure_case["query"],
            as_of=datetime.fromisoformat(failure_case["as_of"].replace("Z", "+00:00")),
        )
    except PlatformError as exc:
        failure_code = exc.code
    check(
        "P2-本体校验 缺失有效字段映射时拒绝编译",
        failure_code == failure_case["expected_code"],
        f"code={failure_code}",
    )

    gateway = await bootstrap_gateway()
    service = gateway.service
    for case in dataset["query_cases"]:
        result = await service.run_semantic_query(
            case["query"], "token-sales-read", as_of=fixed_as_of
        )
        values = sorted(row["value"] for row in result["result"])
        check(
            f"P2-受控执行 {case['query']}",
            values == sorted(case["expected_values"])
            and result["plan"]["dimensions"] == case["expected_dimensions"]
            and bool(result["provenance_ids"]),
            f"values={values}, dimensions={result['plan']['dimensions']}",
        )

    compiled = await service.compile_semantic_query(
        determinism_case["query"], "token-sales-read", as_of=fixed_as_of
    )
    plan_id = compiled["plan"]["plan_id"]
    check(
        "P2-指标视图 计划复用销售总览视图与维度定义",
        any(view["view_urn"] == "urn:view:sales_overview:v1" for view in compiled["views"])
        and any(dimension["name"] == "region" for dimension in compiled["dimensions"]),
        f"views={[view['view_urn'] for view in compiled['views']]}",
    )
    replay = await service.replay_semantic_plan(plan_id, "token-sales-read")
    recorded = await service.get_semantic_plan(plan_id, "token-sales-read")
    check(
        "P2-计划回放 哈希一致且执行记录可审计",
        replay["plan"]["plan_hash"] == compiled["plan"]["plan_hash"]
        and sorted(row["value"] for row in replay["result"]) == [15500.0, 21800.0]
        and len(recorded["executions"]) >= 2,
        f"plan={plan_id}, executions={len(recorded['executions'])}",
    )
    audit = await service._audit.query(tenant="acme")
    check(
        "P2-治理审计 语义编译/查询/回放写入审计表",
        {"semantic_compile", "semantic_query", "semantic_replay"}.issubset(
            {row["tool"] for row in audit}
        ),
        f"tools={sorted({row['tool'] for row in audit})}",
    )

    with tempfile.TemporaryDirectory(prefix="phase2-eval-") as workspace:
        semantics_dir = Path(workspace) / "semantics"
        shutil.copytree(SEMANTICS_DIR, semantics_dir)
        temp_repo = SemanticRepository(semantics_dir)

        publish_case = dataset["ontology_publish_case"]
        document = temp_repo.ontology.model_dump(mode="json")
        document["version"] = publish_case["new_version"]
        document["description"] = publish_case["description"]
        temp_repo.publish_ontology(document)
        archived = temp_repo.ontology_version("1.0.0")
        republish_rejected = False
        try:
            temp_repo.publish_ontology(document)
        except ContractViolationError:
            republish_rejected = True
        check(
            "P2-本体版本化 新版本发布且旧版本归档不可覆盖",
            temp_repo.ontology.version == publish_case["new_version"]
            and archived is not None
            and republish_rejected
            and [item["version"] for item in temp_repo.ontology_versions()]
            == ["1.0.0", publish_case["new_version"]],
            f"versions={temp_repo.ontology_versions()}",
        )

        version_case = dataset["version_case"]
        created = temp_repo.create_metric_version(
            version_case["metric_urn"], version_case["changes"]
        )
        cloned = temp_repo.mappings_for_metric(
            created.metric_urn, datetime(2030, 1, 1, tzinfo=timezone.utc)
        )
        check(
            "P2-指标版本化 口径变更生成 vN+1 并复制有效映射",
            created.metric_urn == version_case["expected_new_urn"]
            and temp_repo.metric(version_case["metric_urn"]) is not None
            and bool(cloned)
            and temp_repo.resolve_metric("订单量").metric_urn
            == version_case["expected_new_urn"],
            f"created={created.metric_urn}, mappings={len(cloned)}",
        )

    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
