# ADR-012 阶段 2：AI-Ready 语义层（本体 + 确定性编译器 + 指标视图）

## 背景

阶段 0/1 完成后的审计矩阵显示：语义层只有 `Entity`/`Metric`/`FieldMapping` 三类基础模型与别名子串匹配，
没有本体（属性/关系/规则/动作）、没有确定性语义编译器、指标视图与维度未建模，
口径变更只做到"拒绝原地修改"但缺少"新建 vN 版本"的合法入口。

## 决策

1. **本体模型声明式版本化**：新增 `semantics/ontology.yaml`，定义实体（含属性、关键词、`metric_urns` 绑定）、
   关系（含 join 路径字段）、规则（`disambiguation` / `validation`）与动作（`aggregate` / `aggregate_by_dimension` /
   `trend`）。发布新版本必须递增版本号，旧版本自动归档到 `semantics/versions/ontology-vX.Y.Z.yaml`，
   已发布快照不可覆盖（`SemanticRepository.publish_ontology`）。
2. **确定性语义编译器**：`core/semantic_layer/compiler.py` 实现
   `查询 → 候选指标提示 → 本体规则消歧 → 实体线索 → 参数化 AST → 本体校验 → 受控执行`，
   不使用 LLM；同输入产出同一计划哈希/计划 ID（`plan-<sha256前16位>`）。歧义无法消解时抛出
   `AmbiguousQueryError`（`AMBIGUOUS_QUERY`）并列出候选，fail-closed 不猜测。
3. **参数化查询 AST**：`QueryAST` 由 `scan/join/filter/aggregate/group_by/order_by/limit` 节点组成，
   所有字面量放入 `parameters`，过滤器只引用 `value_param`；执行器 `ControlledQueryExecutor`
   只解释该 AST，不支持任意 SQL/表达式。
4. **指标视图与维度**：新增 `semantics/views.yaml` 定义维度（分类/时间）与指标视图；
   视图口径（`metrics`/`dimensions`）变更必须升 `view_urn` 版本，展示字段可原地编辑。
   `search_context`、`query_timeseries`、Admin 语义查询与前端编译回放共用同一仓库与视图/维度定义。
5. **指标版本化**：新增 `create_metric_version`，口径变更只能生成 vN+1 新 URN 并复制有效字段映射；
   `update_metric` 仍拒绝原地修改口径字段。
6. **计划持久化与回放**：`SemanticPlanStore` 将编译计划与每次执行按 tenant 持久化到
   `PLATFORM_DATA_DIR/semantic_plans.json`；Admin 通过 `/api/v1/semantic/*` 提供编译、受控执行、
   计划查询与回放（回放先重编译校验 `plan_hash` 一致）。
7. **治理接线**：Admin 语义查询在编译/执行/回放三处写审计（`semantic_compile` / `semantic_query` /
   `semantic_replay`），执行前校验视图策略、资产目录 ACL、列策略并在 `mask_scope` 内执行列脱敏；
   MCP 工具白名单保持冻结的 7 个工具不变。

## 备选方案

- 在 resolver 内继续堆叠别名匹配：无法表达关系/维度/版本，歧义无解，放弃。
- 引入 LLM 做意图解析：引入不确定性与网络依赖，违反"关键路径确定性"与离线要求，放弃。
- 允许标注直接拼接 SQL：易产生注入与绕过权限，改为参数化 AST + 受控执行器，放弃直接 SQL。

## 后果

- 语义定义新增两个 YAML 文件（`ontology.yaml`、`views.yaml`），仓库需校验一致性（实体与指标 URN 绑定、
  关系实体存在、规则目标指标存在、视图引用指标/维度存在）。
- 新增 Admin 端点与前端"本体模型/视图与维度/语义编译与回放"标签页；`check_phase2.py` 纳入
  `scripts/verify_offline.sh`。
- 后续阶段（质量规则、DAG、BI 看板）应复用本体、视图/维度与编译计划，而不是另起语义解析逻辑。
