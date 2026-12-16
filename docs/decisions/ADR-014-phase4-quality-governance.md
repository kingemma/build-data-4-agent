# ADR-014 阶段 4：数据质量引擎与治理 Agent

## 背景

阶段 3 完成后，平台具备混合检索与 Volume 入口，但缺少数据质量治理闭环：无声明式质量规则、无字段剖析与分布漂移检测、无告警与阻断、无把质量结论接入检索与事实查询的拦截，也没有建议规则/标签/元数据的治理 Agent。

## 决策

1. **质量模型与声明式规则**：`core/quality/models.py` 定义 `RuleType`（`completeness`/`freshness`/`uniqueness`/`validity`/`consistency`）、`DriftMethod`（`ks`/`psi`/`wasserstein`/`chi_square`/`js`）、`AlertKind`/`AlertStatus`、`SuggestionKind`（`pii_detection`/`rule_recommendation`/`metadata_completion`）、`TargetSelector`、`QualityRule`、`QualityRuleDocument`、`QualityProfile`、`DriftResult`、`QualityAlert`、`QualityBlock`、`QualityFact`、`QualityRun`、`AgentSuggestion`、`AgentRun`、`AgentAnalysis`、`RootCauseDiagnosis`。规则声明在版本化文件 `config/quality_rules.yaml`（路径可由 `PLATFORM_QUALITY_RULES_PATH` 覆盖，缺失/非法 fail-closed），`QualityRuleStore` 原子写回（临时文件 + `os.replace`），`upsert_rule` 更新时自动递增 `version`。
2. **质量事实与拦截模型**：质量运行将每个目标的结果写成 `qfact-<ulid>` 质量事实（`metric_urn = urn:metric:quality_<type>:v1`，带 `provenance`：`quality://<tenant>/runs/<run>`、`rule://<id>@v<N>`、`target://<label>` 与 `valid_from/valid_to`），过期查询抛 `QualityFactExpiredError`（`FACT_EXPIRED`，HTTP 410）。规则失败生成 `QualityAlert`；标记 `blocking` 的规则额外生成 `QualityBlock`（按 `event_ids`；`freshness` 类型阻断整个目标），重跑通过或告警 `resolve` 时释放阻断。被阻断事件在权限网关中记为 `PolicyDecision(kind="row", decision="deny", reason="质量规则阻断: <rule>")` 并写审计；仅命中阻断数据时 `search_context`/`get_fact`/`explain_provenance`/`query_timeseries`/`describe_video`/`replay_trajectory` 抛 `QualityBlockedError`（`QUALITY_BLOCKED`，HTTP 409），不降级返回部分数据。契约冻结，未新增 `PolicyDecision` 枚举值。
3. **剖析与漂移**：`engine.py` 的 `flatten_payload`/`field_value`/`build_profile` 支持 `$event_id`/`$source_id` 等特殊字段，数值字段输出 10 桶直方图，分类字段输出 top-50 值计数 + `__other__`；`drift.py` 的 `compute_drift` 对齐 20 桶直方图（数值/分类），实现 KS、PSI、Wasserstein（按基线极差归一化）、双样本卡方（+0.5 平滑、正则化伽马 Q 求 p 值）与 log2 JS 散度；阈值来自 `QualityRuleDocument.drift`（`ks`/`psi`/`wasserstein`/`chi_square_p`/`js`），`chi_square` 方法使用 `chi_square_p` 作为判定阈值。
4. **存储与租户隔离**：`core/quality/store.py` 的 `QualityStore` 基于 SQLite（`default_data_dir()/quality.db`，惰性建表），表包括 `quality_runs`/`quality_profiles`/`quality_drift`/`quality_alerts`/`quality_blocks`/`quality_facts`/`quality_suggestions`/`quality_agent_runs`，所有查询按 `tenant` 隔离；跨租户目标/规则操作拒绝（`PERMISSION_DENIED`）。
5. **确定性治理 Agent**：`core/quality/governance_agent.py` 的 `GovernanceAgent` 不调用外部 LLM，按规则确定性检测 PII（邮箱/手机号/身份证/银行卡 + 字段名关键词）、推荐规则（完整性/唯一性/有效性/新鲜度）、建议元数据（补 `pii`/`quality-monitored` 标签与字段），并支持 `analyze` 与针对规则违规/漂移的 `diagnose`（输出证据与修复建议）。所有建议需人工 `accept` 后才写入规则或资产（来源标记 `agent`），`reject` 只记录状态，不会自动改动配置。
6. **服务与审计**：`QualityService` 写审计事件 `quality_rule_upsert`、`quality_rule_delete`、`quality_profile`、`quality_run`、`quality_drift`、`quality_alert_update`、`quality_agent_analyze`、`quality_agent_diagnose`、`quality_suggestion_accept|reject`。
7. **Admin API 与前端**：新增 `/api/v1/quality/*` 端点（状态、规则 CRUD、运行、剖析、漂移、告警、阻断、质量事实、Agent 分析与建议接受/拒绝/诊断/运行历史），写操作需 `admin:write`；`_raise_platform` 将 `QUALITY_BLOCKED`→409、`FACT_EXPIRED`→410、`*NOT_FOUND`→404。前端新增 `web/src/views/QualityView.vue`（规则与运行 / 剖析与漂移 / 告警与阻断 / 治理 Agent 四个标签页）与路由 `/quality`，仅通过 `/api/v1` 调用。MCP 工具白名单保持冻结的 7 个工具。

## 备选方案

- 在 `contracts/` 中为 `PolicyDecision` 新增 `quality`/`block` 枚举：`contracts/` 已冻结，修改需升契约版本并同步全部评测；改为复用 `kind="row", decision="deny"` 并在 `reason` 标注质量阻断。
- 治理 Agent 接入 LLM 生成规则/诊断：与离线确定性及禁止公网约束冲突，且引入不可复现输出；改为确定性实现，模型推荐留作后续扩展点。
- 阻断信息放在内存集合：重启后丢失且多进程不一致；改为 SQLite 持久化表并按租户查询。

## 后果

- 质量规则文件写回会真实修改 `config/quality_rules.yaml`，测试与评测必须隔离 `PLATFORM_QUALITY_RULES_PATH` 与 `PLATFORM_DATA_DIR`。
- 质量事实的 `metric_urn` 遵循 `^urn:metric:[a-z0-9_]+:v[0-9]+$`，与语义层指标解析兼容。
- 求解推荐规则不做自动应用，人工审核步骤保留在 Admin API/前端闭环内。
- 后续阶段（阶段 5 管线 expectations、阶段 6/7 的告警与看板）应复用 `QualityService`/`QualityStore`，不要另起质量存储或阻断逻辑。
