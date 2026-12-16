# 运行手册

## 日常开发

```bash
uv sync
uv run pytest -q
uv run python evaluations/runners/check_m0.py
uv run python evaluations/runners/check_m1.py
uv run python evaluations/runners/check_m2.py
uv run python evaluations/runners/check_m3.py
```

前端：

```bash
cd web
pnpm install --offline
pnpm dev
```

Admin API：

```bash
uv run uvicorn core.admin_api.app:app --port 8000
```

## 配置

所有配置项（后端、前端构建期、compose 编排）统一在 `infra/.env.example` 声明；代码通过 `core/infra/env_keys.py` 的常量引用，禁止散落字符串字面量。部署时复制为 `infra/.env`（已被 Git 忽略），`docker compose --project-directory infra` 会自动加载；前端 VITE_ 变量经 compose build args 在构建期注入。`tests/test_env_contract.py` 会校验三者不漂移。

## 数据治理（阶段 1）

统一资产目录、数据源注册表、解析血缘与数据策略都跟随 `PLATFORM_DATA_DIR`；未配置时开发态默认落到 `.runtime/data`，事件、payload、轨迹、审计、资产目录、数据源与解析血缘均为文件持久化（重启不丢）。开发态 `.runtime/data` 为本地运行目录，已被 Git 忽略；测试通过 `tests/conftest.py` 为每个用例注入独立 `PLATFORM_DATA_DIR`。资产目录通过 `POST/GET /api/v1/assets` 注册/查询，支持 `table`、`volume`、`model`、`external` 四类资产与 `catalog.schema.asset` 三级命名空间。未登记资产默认拒绝（`can_read_asset` fail-closed）；`semantics/mappings.yaml` 的 `asset_ref` 把指标字段映射到资产，运行时须先在资产目录登记，夹具引导（`bootstrap_gateway`）会按夹具 tenant 自动登记映射引用的资产，`explain_provenance` 会展开 `field_mapping → asset → column`，语义页血缘抽屉也会展示资产与 `asset_ref.source_field` 列血缘。

命名空间级默认 scope 通过 `GET /api/v1/asset-namespaces/scopes` 与 `PUT /api/v1/asset-namespaces/scopes/{namespace}` 管理（`catalog` 或 `catalog.schema`），资产未显式配置 scope 时逐层继承；前端资产页提供“命名空间 ACL”对话框。`external` 资产为免 ETL 镜像源：登记后 `mirror_status=pending`，通过 `POST /api/v1/assets/{full_name}/sync` 校验 `source_ref` 已在数据源注册表登记且健康后更新为 `mirrored` 并记录 `mirrored_at`，源不存在或 `down` 时返回 409 并持久化 `failed`；前端资产页显示镜像状态并提供“同步镜像”。

数据源注册表持久化到 `PLATFORM_DATA_DIR/sources.json`，通过 `GET/POST/PATCH/DELETE /api/v1/sources` 管理并严格按 tenant 隔离；`reconnect` 会结合适配器健康快照更新持久化 health。

权限策略定义来自版本化文件 `config/policies.yaml`（`scope → 可见视图`），文件缺失时 fail-closed，不再在代码里内置默认策略；`PATCH /api/v1/policies` 才写回同一文件。

行/列/标签策略默认定义在版本化文件 `config/data_policies.yaml`（缺失时 fail-closed），可通过 `GET/PATCH /api/v1/data-policies` 读取与整体替换；前端策略页的“运行时数据策略”为结构化表单（按 scope 编辑行规则、列规则与标签规则），不再直接编辑裸 JSON：

```yaml
version: "1.0.0"
policies:
  sales:read:
    rows:
      - field: region
        allowed_values: [华东区]
    columns:
      analytics.sales.orders:
        deny: [amount]
        mask: [customer_email]
    deny_tags: [pii]
    require_tags: [approved]
```

`rows` 为白名单过滤，payload 缺失字段或无法读取时拒绝；`columns.deny` 直接拒绝事实/查询，`columns.mask` 在读取 payload 时替换为 `***`；`deny_tags` / `require_tags` 是基于资产 `tags` 的 ABAC 规则（命中 deny 或未满足 require 即拒绝）。策略每次调用都重新读取，Admin PATCH 后即时生效。OBO 令牌签发入口 `POST /api/v1/auth/obo` 在策略页“OBO 签发”标签页提供表单（被代理人 subject + 收窄后的 scopes，返回 token 与 effective_scopes）。

Phase 1 能力评测集位于 `evaluations/datasets/phase1_cases.json`，由 `evaluations/runners/check_phase1.py` 读取执行（覆盖目录 ACL/未登记拒绝、标签 ABAC、列级血缘落盘重启还原、Tracing v2 plan/result/root_cause 与 v2 轨迹回流），已纳入 `scripts/verify_offline.sh` 第 4 步。

OBO 由可信身份层在 token 中注入 `obo_sub`、`obo_tenant`、`obo_scope`，Agent 可见工具参数不暴露这些字段。权限网关要求被代理人与调用方 tenant 一致，并把调用方 scope 与被代理人 scope 求交集后作为有效权限。

Agentic Tracing v2 使用独立契约 `contracts/agent_trace_v2.schema.json`（`urn:schema:agent_trace:v2`），不修改冻结的 v1 契约。每次 MCP 工具调用都会记录 OTel `session_id/span_id/parent_span_id`、step 序号、有效 scopes、OBO 主体、策略决策、资产与列血缘，以及 `plan`（意图/工具/参数）、`result`（状态/事实数/资产数/列数/注入标记）与 `root_cause`（拒绝原因或注入原因）；管理面通过 `GET /api/v1/traces/v2` 读取并在轨迹详情中展示。v2 轨迹使用独立的 `agent_traces_v2` 表，生产环境跟随审计库持久化、开发态落入 `PLATFORM_DATA_DIR/audit.db`，v1 轨迹接口保持不变。

## 语义层（阶段 2）

语义层由四份声明式 YAML 组成，全部纳入 Git：`semantics/ontology.yaml`（实体/属性/关系/规则/动作）、
`semantics/metrics.yaml`（指标口径）、`semantics/mappings.yaml`（字段映射）、`semantics/views.yaml`（维度与指标视图）。
启动时由 `SemanticRepository` 校验并通过 Pydantic 加载；本体与视图定义自洽性校验失败会直接拒绝加载。

- **本体版本化**：`GET /api/v1/ontology` 返回当前本体、版本列表、维度与视图；`GET /api/v1/ontology/versions`、
  `GET /api/v1/ontology/versions/{version}` 查询当前与归档版本；`POST /api/v1/ontology/versions` 发布新版本
  （版本号必须递增，旧版本自动归档到 `semantics/versions/ontology-vX.Y.Z.yaml`，已发布快照不可覆盖）。
  前端语义层页"本体模型"标签页提供结构化编辑器、版本历史查看与发布。
- **指标版本化**：`PUT /api/v1/metrics` 仍只允许修改展示字段；口径字段（`entity_type/aggregation/field/kind`）
  变更必须通过 `POST /api/v1/metrics/{urn}/versions` 生成 vN+1 新指标 URN，系统会复制有效字段映射并把新版本
  作为该指标族的默认解析结果；`GET /api/v1/metrics/{urn}/versions` 列出该指标族全部版本。
- **维度与视图**：`GET/POST /api/v1/dimensions` 管理维度；`GET /api/v1/metric-views`、`PUT /api/v1/metric-views`
  管理视图展示配置，`POST /api/v1/metric-views/{view_urn}/versions` 对 `metrics`/`dimensions` 口径变更升版本。
- **确定性语义编译器**：`SemanticCompiler` 不依赖 LLM，按"候选指标提示 → 本体消歧规则 → 实体线索 → 同族最高版本"
  解析指标；仍存在多个候选时 fail-closed 返回 `AMBIGUOUS_QUERY` 与候选列表。生成的计划包含动作、维度、过滤、
  join 路径、本体校验结果、`explain` 步骤与参数化 AST（`scan/join/filter/aggregate/group_by/order_by/limit`）。
  相同查询、`as_of` 与 `dimensions` 始终产出同一 `plan_id`（`plan-<sha256前16位>`）与 `plan_hash`。
- **受控查询与回放**：`POST /api/v1/semantic/compile` 仅编译并持久化计划；`POST /api/v1/semantic/query` 编译并执行；
  `GET /api/v1/semantic/plans`、`GET /api/v1/semantic/plans/{plan_id}` 查询计划与执行记录；
  `POST /api/v1/semantic/plans/{plan_id}/replay` 重新编译校验 `plan_hash` 后重放并追加执行记录。
  查询执行前强制校验视图策略、资产目录 ACL 与列策略，列脱敏在 `mask_scope` 内生效并在响应 `masked_columns` 标注；
  编译/执行/回放分别以 `semantic_compile` / `semantic_query` / `semantic_replay` 写入审计表。
  这些能力仅为 Admin/内部能力，MCP 白名单仍保持冻结的 7 个工具。
- **MCP 侧行为**：`search_context` 的指标解析改走确定性编译器（支持本体消歧、过滤条件与维度分组，分组事实在
  claim 末尾附带维度值）；`query_timeseries` 会校验 `metric_urn` 存在且与 `entity_ref.type` 的实体类型一致。
- **前端**：语义层页（/semantics）包含"指标定义 / 本体模型 / 视图与维度 / 语义编译与回放"四个标签页。
- **评测**：`evaluations/datasets/phase2_cases.json` 由 `evaluations/runners/check_phase2.py` 执行，
  覆盖本体模型、消歧、歧义 fail-closed、确定性哈希、本体校验失败、受控执行（过滤/分组）、视图复用、
  计划回放与审计、本体/指标版本化；已纳入 `scripts/verify_offline.sh` 第 4 步。

## 混合检索与 Volume（阶段 3）

检索配置由 `config/retrieval.yaml` 声明（`version`/`embedding`/`rerank`/`hybrid`），缺失或非法 fail-closed。
embedding 与 rerank 端点通过环境变量注入，不写入仓库：

```bash
PLATFORM_EMBEDDING_URL=http://127.0.0.1:38888/v1/embeddings
PLATFORM_EMBEDDING_MODEL=<embedding-model>
PLATFORM_EMBEDDING_API_KEY=<optional-key>
PLATFORM_RERANK_URL=http://127.0.0.1:38892/v1/rerank
PLATFORM_RERANK_MODEL=<rerank-model>
PLATFORM_RERANK_API_KEY=<optional-key>
```

- **端点行为**：配置了 URL 即启用 HTTP provider（OpenAI 兼容 embedding / rerank），未配置时回落到离线确定性基线
  `local_hash`（特征哈希向量）+ `lexical`（词面重排）。端点维度自适应，不强制固定维度。
- **provider 协议与失败模式**：原始 `[0.0]` 占位已移除；未配置端点且不在基线模式时 fail-closed；
  `local_hash` 向量仅作框架/权限过滤验证，不作为语义质量验收。
- **混合检索流程**：`HybridRetriever` 负责 keyword + vector + rerank 加权融合（`candidate_k`/`top_k`/权重取自配置）；
  候选先在向量索引层按 `tenant`、`as_of` 与 scopes ⊆ 允许集合做 SQL 预过滤，再在网关层做事件 ACL 与行策略
  （`can_read_payload`）过滤，最后只对候选集做 rerank。`min_vector_score` 仅用于纯向量召回。
- **越权处理**：被拒绝的候选会记录在检索统计（`denied_scope`/`denied_row`）并写审计，不返回任何部分数据；
  `search_context` 复用同一路径。
- **索引持久化**：`VectorIndexStore` 将向量写入 `PLATFORM_DATA_DIR/retrieval_index.db`（SQLite 表 `retrieval_vectors`，
  主键 `(tenant, doc_id)`），事件入库时同步写入索引，重启后仍可检索。
- **Admin 接口**（内部能力，MCP 白名单不变）：`GET /api/v1/retrieval/status`（任一有效令牌）、
  `POST /api/v1/retrieval/search`（需 `search_context` scope 或 `admin:read`，审计 `retrieval_search`）、
  `POST /api/v1/retrieval/reindex`（需 `admin:write`，按租户清空并重建索引，审计 `retrieval_reindex`）。
- **Volume 目录**：`VolumeStore` 在 `PLATFORM_DATA_DIR/volumes/<full_name>/` 下维护 `manifest.json` 与
  `blobs/<sha256>`（内容寻址、引用计数去重），`normalize_volume_path` 拒绝空路径/绝对路径/`..`/`:`；
  `VolumeMediaAdapter` 将 Volume 中的 JSON 数组或 JSONL 文件转为事件（`payload_ref = volume://<vol>/<path>#NNNN`，
  确定性 ULID），源类型按 payload/记录 metadata/媒体/标签推断，缺省 `business_system`。
  Admin 端点：`POST/GET /api/v1/volumes`（创建/列举，列举按资产 ACL 过滤）、
  `GET/POST /api/v1/volumes/{full_name}/files`（列表/上传，单文件上限 10MB，上传与列表写审计）、
  `GET/DELETE /api/v1/volumes/{full_name}/files/{file_path:path}`、
  `POST /api/v1/volumes/{full_name}/files/{file_path:path}/ingest`（触发事件接入并写审计）。
- **媒体后端开关**：`PLATFORM_VIDEO_BACKEND=baseline|vus`、`PLATFORM_CUA_BACKEND=baseline|opencua`；
  选 `vus`/`opencua` 但本地制品缺失时 fail-closed（`PlatformError`，code `OPENCUA_UNAVAILABLE` 等），不静默降级。
- **前端**：新增 `/retrieval`（混合检索：状态、检索、重建索引）与 `/volumes`（Volume 创建/列举、文件上传/下载/删除/接入）。
- **评测**：`evaluations/datasets/retrieval_cases.json` 由 `evaluations/runners/check_phase3.py` 执行，
  覆盖 5 条查询的召回/精度、零权限泄漏、行/列策略、token 预算收敛与 Volume 端到端接入，共 17 项检查；
  已纳入 `scripts/verify_offline.sh` 第 4 步。

## 数据质量与治理 Agent（阶段 4）

质量规则由 `config/quality_rules.yaml` 声明（路径可用 `PLATFORM_QUALITY_RULES_PATH` 覆盖，缺失或非法 fail-closed）。
当前默认规则覆盖 `orders` 的金额完整性（blocking）、新鲜度、订单号唯一性、区域有效性、异常一致性，以及 `device_alerts` 的告警 ID 完整性；同时声明质量事实有效期 `fact_validity_minutes` 与漂移阈值
（`ks`/`psi`/`wasserstein`/`chi_square_p`/`js`）。

- **五类规则**：`completeness`、`freshness`、`uniqueness`、`validity`、`consistency`；每条规则含 `target`（`TargetSelector`）、
  阈值/参数与 `blocking` 标志，更新自动递增 `version`。
- **五类漂移方法**：`ks`、`psi`、`wasserstein`、`chi_square`、`js`；剖析数值字段为 10 桶直方图、分类字段为 top-50 + `__other__`，
  漂移计算对齐 20 桶直方图（`chi_square` 使用 `chi_square_p` p 值阈值）。
- **质量事实与阻断**：`POST /api/v1/quality/run` 为每个目标生成 `qfact-<ulid>` 质量事实（`metric_urn = urn:metric:quality_<type>:v1`，
  带 `provenance` 与 `valid_from/valid_to`），过期读取返回 `FACT_EXPIRED`（HTTP 410）。失败规则生成告警；
  `blocking` 规则生成阻断（`freshness` 阻断整个目标），重跑通过或告警 `resolve` 时释放；被阻断事件在检索与事实查询中被拒绝
  并写审计，仅命中阻断数据时返回 `QUALITY_BLOCKED`（HTTP 409），不降级返回部分数据。
- **存储**：`QualityStore` 使用 `PLATFORM_DATA_DIR/quality.db`（SQLite，按租户隔离，表包括 runs/profiles/drift/alerts/blocks/
  facts/suggestions/agent_runs）。
- **治理 Agent**（确定性，不调用外部模型）：`POST /api/v1/quality/agent/analyze` 检测 PII（邮箱/手机号/身份证/银行卡及字段名关键词）、
  推荐规则、建议元数据标签；`POST /api/v1/quality/agent/diagnose` 输出规则违规/漂移的证据与修复建议；建议需
  `POST /api/v1/quality/agent/suggestions/{id}/accept` 才写入规则或资产，`reject` 仅记录状态。
- **Admin 接口**（内部能力，MCP 白名单不变）：`GET /api/v1/quality/status`、`GET/POST /api/v1/quality/rules`、
  `PUT/DELETE /api/v1/quality/rules/{rule_id}`、`POST /api/v1/quality/run`、`POST /api/v1/quality/rules/{rule_id}/run`、
  `GET /api/v1/quality/runs`、`GET /api/v1/quality/runs/{run_id}`、`POST /api/v1/quality/profile`、`GET /api/v1/quality/profiles`、
  `GET /api/v1/quality/profiles/{profile_id}`、`POST/GET /api/v1/quality/drift`、`GET /api/v1/quality/alerts?status=`、
  `PATCH /api/v1/quality/alerts/{alert_id}`（`action=ack|resolve|reopen`，`note`）、`GET /api/v1/quality/blocks`、
  `GET /api/v1/quality/facts`、`/api/v1/quality/agent/*`；所有写操作需 `admin:write` 并写审计
  （`quality_rule_upsert`/`quality_rule_delete`/`quality_profile`/`quality_run`/`quality_drift`/`quality_alert_update`/
  `quality_agent_analyze`/`quality_agent_diagnose`/`quality_suggestion_accept`/`quality_suggestion_reject`）。
- **前端**：新增 `/quality` 页面（规则与运行 / 剖析与漂移 / 告警与阻断 / 治理 Agent 四个标签页），仅调用 `/api/v1`。
- **评测**：`evaluations/datasets/phase4_cases.json` 由 `evaluations/runners/check_phase4.py` 执行，
  覆盖 5 类规则、5 类漂移（含分布偏移检验）、剖析、脏数据失败+告警+阻断、质量 fact provenance/过期、
  `search_context`/`get_fact` 阻断与审计、漂移告警闭环、Agent 分析与建议落地、Admin API 与前端接线，共 12 项检查；
  已纳入 `scripts/verify_offline.sh` 里程碑循环。
- **测试隔离**：测试与评测必须设置独立的 `PLATFORM_QUALITY_RULES_PATH` 与 `PLATFORM_DATA_DIR`，避免污染
  `config/quality_rules.yaml` 与 `.runtime/`。

## 声明式管线与调度（阶段 5）

管线与连接器由 `config/pipelines.yaml`、`config/connectors.yaml` 声明（路径可分别用 `PLATFORM_PIPELINES_PATH`、
`PLATFORM_CONNECTORS_PATH` 覆盖，缺失或非法 fail-closed）；`file` 连接器输入限制在 `PLATFORM_PIPELINE_INPUT_DIR`
根目录内，拒绝绝对路径与 `..` 穿越。默认样例包含 `pipeline-sales-orders`（ODS→DWD→DIM→DWS→ADS 分层，含 join、
聚合、5 类 expectation）与依赖它的 `pipeline-orders-anomaly-ads`。

- **连接器类型**：`volume`（从 Volume 读取 JSON/JSONL，按租户隔离）、`file`（本地输入根目录 JSON/JSONL）、
  `http`（GET JSON，`records_path` 点路径，`token_env` 指定令牌环境变量名）。配置禁止内联 password/secret/token 等字段；
  更新自动递增 `revision`，被管线引用的连接器禁止删除（409）。
- **分层管线与变换**：层类型 `ods`/`dwd`/`dws`/`dim`/`ads`，第一层必须为 ODS；`source_layer` 缺省为上一层，可在层内
  `join` 已计算层。操作步骤：`select`/`rename`/`cast`/`filter`/`derive`/`dedup`/`aggregate`/`limit`/`join`；
  `derive` 只允许确定性函数。更新管线自动递增 `version`，被其他管线依赖时禁止删除（409）。
- **expectations 与阻断**：`not_null`/`unique`/`range`/`regex`/`accepted_values`/`row_count`/`freshness`；
  `severity=fail` 使运行失败且**不覆盖既有物化表**，`warn` 允许运行成功但记录告警。失败 expectation 写入质量告警
  （`kind=expectation`，可在 `/api/v1/quality/alerts` 处置）。
- **幂等与物化**：带 `logical_date` 或显式 `idempotency_key` 的重复运行返回同一运行结果；物化表在单个 SQLite 事务中
  整体替换，按 `(tenant, pipeline_id, layer_id)` 隔离，持久化于 `PLATFORM_DATA_DIR/pipelines.db`。
- **DAG 与调度**：`run_dag` 补齐上游依赖后按拓扑序执行，上游失败时下游标记 `skipped` 并记录 `blocked_by`；
  `schedule.cron` 为标准 5 字段 cron（UTC 兼容无系统 tzdata），`scheduler_tick` 为外部触发的确定性 tick，
  同槽位重复 tick 不重复执行。生产需外部定时调用 tick（如系统 cron/CI）。
- **CI/CD Bundle**：导出连接器 + 管线 + 质量规则 + `checksum`（sha256 规范化 JSON）与产物计数，落盘
  `PLATFORM_DATA_DIR/bundles/<bundle_id>.json`；离线校验命令：
  ```bash
  .venv/Scripts/python.exe -m core.pipeline.bundle verify .runtime/data/bundles/<bundle_id>.json
  ```
- **Admin 接口**（内部能力，MCP 白名单不变）：`GET /api/v1/pipelines/status`、`GET/POST /api/v1/pipelines`、
  `GET/PUT/DELETE /api/v1/pipelines/{pipeline_id}`、`POST /api/v1/pipelines/{pipeline_id}/run`、
  `GET /api/v1/pipelines/runs`、`GET /api/v1/pipelines/runs/{run_id}`、`POST /api/v1/pipelines/dag/run`、
  `GET /api/v1/pipelines/dag/runs`、`GET /api/v1/pipelines/dag/runs/{dag_run_id}`、
  `POST /api/v1/pipelines/scheduler/tick`、`GET /api/v1/pipelines/scheduler/status`、
  `GET /api/v1/pipelines/tables`、`GET /api/v1/pipelines/tables/{pipeline_id}/{layer_id}`、
  `GET/POST /api/v1/pipelines/bundles`、`GET /api/v1/pipelines/bundles/{bundle_id}`、
  `POST /api/v1/pipelines/bundles/{bundle_id}/verify`、`GET/POST /api/v1/connectors`、
  `GET/PUT/DELETE /api/v1/connectors/{connector_id}`、`POST /api/v1/connectors/{connector_id}/test`；
  写操作需 `admin:write`，读操作需 `admin:read`，写/运行/拒绝写审计（`connector_*`/`pipeline_*`/`bundle_*`）。
- **前端**：新增 `/pipelines` 页面（管线与运行 / 物化表 / 连接器 / 调度与 Bundle 四个标签页），仅调用 `/api/v1`。
- **评测**：`evaluations/datasets/phase5_cases.json` 由 `evaluations/runners/check_phase5.py` 执行，覆盖声明式配置
  fail-closed、cron、volume/file/http 连接器与路径安全、分层变换与 expectations、物化与幂等、脏数据阻断+告警+审计、
  warn 告警、DAG 顺序/跳过/删除保护、调度 tick/状态、Bundle 校验与篡改检测、租户隔离、Admin API 与前端接线，共 12 项检查；
  已纳入 `scripts/verify_offline.sh` 里程碑循环。
- **测试隔离**：测试与评测必须设置独立的 `PLATFORM_PIPELINES_PATH`、`PLATFORM_CONNECTORS_PATH`、
  `PLATFORM_PIPELINE_INPUT_DIR` 与 `PLATFORM_DATA_DIR`，避免污染仓库 YAML 与 `.runtime/`。

## 多 Agent、审核、记忆与安全加固（阶段 6）

Agent、流水线与工作区规则分别由 `config/agents.yaml`、`config/workspace_rules.yaml` 声明（路径可由
`PLATFORM_AGENTS_PATH`、`PLATFORM_WORKSPACE_RULES_PATH` 覆盖，缺失或非法 fail-closed）；安全策略由
`config/security.yaml` 声明（`PLATFORM_SECURITY_PATH` 覆盖）。运行时状态持久化于 `PLATFORM_DATA_DIR/agents.db`
（审批/运行/记忆）与 `security.db`（熔断事件与重置记录）。

- **声明式 Agent**：`allowed_tools` 必须为 MCP 白名单 7 工具的非空子集；scopes 仅允许只读数据 scope（禁止
  `admin:*` 与非 `:read`）；更新自动递增 `revision`；被流水线引用的 Agent 禁止删除（409）。
- **子 Agent 运行与流水线**：`POST /api/v1/agents/{agent_id}/run` 签发仅含该 Agent 声明 scope 的 `agent:<id>`
  令牌并经网关调用工具；`workspace_rule` 按 enabled + 工作区匹配（含 `*`）按优先级降序加载。流水线按步顺序执行，
  支持 `{var}` 模板与 `steps.<step_id>`/`fact_id` 自动串联，失败后剩余步骤标记 `skipped`；运行摘要写入 L2 情景记忆。
- **Owner 审核**：subject 为 `owner` 的调用者直接生效；其他调用者创建 `pending` 审批（`apr-*`）。仅审批 owner 或
  `owner` 可决策且禁止自审批；`POST /api/v1/approvals/{id}/approve|reject` 原子抢占，重复决策返回 409。
  配置变更类审批通过后落盘并标记 `applied`，拒绝不落盘。
- **四层记忆**：L1 工作记忆（必须 `session_id`，默认 TTL 1h）、L2 情景记忆（按工作区，默认 TTL 24h）、
  L3 长期结构化记忆（必须 `key`，按 key 版本化并保留历史，支持 `as_of` 回溯）、L4 共享知识（仅经
  `POST /api/v1/memory` 提交 L4 或 `POST /api/v1/memory/share` 生成 `memory_share` 审批，Owner 通过后对源工作区、
  显式 `shared_workspaces` 或 `*` 可见）。过期条目可搜索过滤或 `POST /api/v1/memory/evict` 清理。
- **HITL 高风险动作**：`POST /api/v1/security/actions/execute` 执行 `pipeline_run`/`quality_rule_upsert`；非 Owner
  在 `security.yaml` 的 `hitl.require_approval_actions` 命中且未带 `approval_id` 时返回 409（detail 含申请 ID），
  Owner 通过后携带 `approval_id` 仅可执行一次；Owner 可直接执行；未知动作 `HITL_ACTION_UNKNOWN`。
- **三要素熔断**：按 `(tenant, workspace)` 在 `window_minutes` 内统计 `permission_denied`/`injection`/`budget_exceeded`
  事件，达阈值即打开熔断，后续运行返回 `CIRCUIT_OPEN`（409）；`POST /api/v1/security/circuit/reset` 仅 Owner 可调用
  （非 Owner 403），写审计 `security_circuit_reset`。
- **注入检测与 AST 护栏**：网关于参数与结果均执行规则 + 结构化双引擎检测（`POST /api/v1/security/inspect` 可离线检查），
  命中且 `dual_engine.block_on_detection=true` 时拒绝并抛 `INJECTION_BLOCKED`；查询 AST 必须含唯一末位 LIMIT
  且不超过 `ast.max_limit`，join/filter/节点总数受限。
- **Admin 接口**（内部能力，MCP 白名单保持 7 工具）：`GET /api/v1/security/status|config|circuit`、
  `POST /api/v1/security/inspect|circuit/reset|actions/execute`；`GET/POST /api/v1/agents`、
  `GET/PUT/DELETE /api/v1/agents/{agent_id}`、`POST /api/v1/agents/{agent_id}/run`、`GET /api/v1/agent-runs`、
  `GET /api/v1/agent-runs/{run_id}`；`GET/POST /api/v1/agent-pipelines`、`GET/PUT/DELETE /api/v1/agent-pipelines/{id}`、
  `POST /api/v1/agent-pipelines/{id}/run`、`GET /api/v1/agent-pipeline-runs`、`GET /api/v1/agent-pipeline-runs/{run_id}`；
  `GET/POST /api/v1/workspace-rules`、`GET/PUT/DELETE /api/v1/workspace-rules/{rule_id}`；
  `GET /api/v1/approvals`、`GET /api/v1/approvals/{approval_id}`、`POST /api/v1/approvals/{id}/approve|reject`；
  `GET /api/v1/memory/layers`、`GET/POST /api/v1/memory`、`POST /api/v1/memory/share|evict`、
  `GET/DELETE /api/v1/memory/{memory_id}`。写操作需 `admin:write`，读操作需 `admin:read`。
- **前端**：新增 `/agents` 页面（智能体与运行 / 工作区规则 / Owner 审批与 HITL / 四层记忆 / 安全加固 五标签）。
- **评测**：`evaluations/datasets/phase6_cases.json` 由 `evaluations/runners/check_phase6.py` 执行，共 13 项检查
  （声明式校验、受控执行与规则命中、流水线与情景记忆、三要素熔断、Owner 审核、L1–L3 记忆、L4 共享、HITL、
  双引擎、AST LIMIT、Admin API、治理审计与前端接线），已纳入 `scripts/verify_offline.sh` 里程碑循环。
- **测试隔离**：测试与评测必须设置独立的 `PLATFORM_AGENTS_PATH`、`PLATFORM_WORKSPACE_RULES_PATH`、
  `PLATFORM_SECURITY_PATH` 与 `PLATFORM_DATA_DIR`，避免污染仓库 YAML 与 `.runtime/`。

## 第三方组件

```bash
bash scripts/clone_third_party.sh
bash scripts/build_third_party.sh
bash scripts/verify_offline.sh
bash scripts/dev_up.sh
```

- 首次 clone 需联网并固定 commit；之后构建与评测必须断网。
- 禁止直接修改 `third_party/` 内源码；补丁放 `third_party/patches/`。
- 版本升级：改 MANIFEST commit → 重跑 clone/build → 全部评测 → 写 ADR。

## 生产存储

生产启动必须显式配置 PRD 组件；任一缺失会 fail-closed，不会退回内存实现：

```bash
PLATFORM_AUDIT_DATABASE_URL=sqlite+aiosqlite:///var/lib/platform/audit.db
PLATFORM_KAFKA_BOOTSTRAP=127.0.0.1:9092
PLATFORM_KAFKA_TOPIC=domain.events
PLATFORM_MINIO_ENDPOINT=127.0.0.1:9000
PLATFORM_MINIO_ACCESS_KEY=minio
PLATFORM_MINIO_SECRET_KEY=<secret>
PLATFORM_QDRANT_URL=http://127.0.0.1:6333
PLATFORM_GRAPHITI_URL=http://127.0.0.1:8001
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4317
```

需本地安装 `aiokafka`、`minio`、`graphiti-core` 后才能进入生产模式。

## 身份与认证

平台同时支持用户名密码与 OIDC 登录，两种登录最终都返回 Bearer token 并复用同一 RBAC。

生产环境必须配置：

```bash
PLATFORM_ENV=production
PLATFORM_OIDC_ISSUER=https://idp.example.com
PLATFORM_OIDC_AUDIENCE=domain-platform
PLATFORM_OIDC_JWKS_URL=https://idp.example.com/.well-known/jwks.json
PLATFORM_OIDC_TENANT_CLAIM=tenant
PLATFORM_OIDC_SCOPE_CLAIM=scope
PLATFORM_USER_STORE=/etc/platform/users.json
PLATFORM_PASSWORD_JWT_SECRET=<至少 32 字节随机密钥>
PLATFORM_LOCAL_TOKEN_ISSUER=domain-platform
PLATFORM_LOCAL_TOKEN_AUDIENCE=domain-platform-web
```

本地用户库只保存 PBKDF2 摘要，示例结构见 `config/users.json`。开发/评测账号：

| 用户名 | 密码 | scopes |
|---|---|---|
| `admin` | `admin123` | admin:read, admin:write, sales:read, timeseries:read |
| `analyst` | `analyst123` | sales:read, timeseries:read |

用户名密码登录：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/password \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"admin123"}'
```

Admin API 使用标准 Bearer 令牌：

```bash
curl -H "Authorization: Bearer <access_token>" http://127.0.0.1:8000/api/v1/evaluations
```

OIDC 授权码 + PKCE 需配置：

```bash
VITE_OIDC_AUTHORITY=https://idp.example.com
VITE_OIDC_CLIENT_ID=domain-platform-web
VITE_OIDC_AUDIENCE=domain-platform
```

`X-Auth-Token` 仅用于本地兼容，不得进入生产调用。

### LoginOne 统一身份认证接入

LoginOne（Node.js OIDC Provider，默认后端 `http://localhost:3000`、登录门户 `http://localhost:5173`）可作为平台企业 OIDC IdP：

1. 在 LoginOne 注册业务客户端（管理端 `POST /api/clients` 或管理后台），`redirect_uris` 必须包含平台回调地址
   `http://<平台主机>:<端口>/oidc/callback`（本地 dev 常见为 `http://localhost:5174/oidc/callback`、`http://127.0.0.1:5174/oidc/callback`）。
   平台以公开客户端 + PKCE（S256）方式换取令牌，无需在浏览器侧保存 `client_secret`。
2. 平台后端环境变量（`<client_id>` 为 LoginOne 返回的 `client_id`）：

```bash
PLATFORM_OIDC_ISSUER=http://localhost:3000
PLATFORM_OIDC_AUDIENCE=<client_id>
PLATFORM_OIDC_JWKS_URL=http://localhost:3000/.well-known/jwks.json
PLATFORM_OIDC_ALGORITHMS=RS256
PLATFORM_OIDC_TENANT_CLAIM=tenant
PLATFORM_OIDC_DEFAULT_TENANT=acme
```

3. 平台前端构建期变量（本地写入 `web/.env.local`，该文件已被 Git 忽略；生产走 `infra/.env` → compose build args）：

```bash
VITE_OIDC_AUTHORITY=http://localhost:3000
VITE_OIDC_CLIENT_ID=<client_id>
VITE_OIDC_AUDIENCE=<client_id>
VITE_OIDC_SCOPE=openid profile email admin:read admin:write sales:read timeseries:read
VITE_OIDC_AUTHORIZE_URL=http://localhost:3000/auth
VITE_OIDC_TOKEN_URL=http://localhost:3000/token
```

注意：

- LoginOne 授权/令牌/元数据端点为 `/auth`、`/token`、`/.well-known/jwks.json`，与平台默认的 `/authorize`、`/oauth/token` 不同，需显式配置 `VITE_OIDC_AUTHORIZE_URL` 与 `VITE_OIDC_TOKEN_URL`。
- LoginOne 签发的 `access_token` 无 `kid` header，平台在缺少 `kid` 时改为遍历 JWKS 中 `alg`/`use` 匹配的签名密钥逐个校验；其令牌也不携带 `tenant` claim，通过 `PLATFORM_OIDC_DEFAULT_TENANT` 指定默认租户（留空时仍拒绝无 tenant 令牌，符合 fail-closed）。
- 授权页展示并写入 `access_token` 的 scope 来自前端请求的 `scope`，需包含平台 RBAC 所需 scope（如 `admin:read admin:write sales:read timeseries:read`）；缺少对应 scope 会登录成功但接口 403。
- `web/src/auth.ts` 在回调中会识别 IdP 返回的 `error`/`error_description`（如用户拒绝授权 `access_denied`）并清理 PKCE state。



开发/评测静态令牌（仅限 `PLATFORM_ENV != production`）：

| 令牌 | 身份 | scopes |
|---|---|---|
| `token-sales-read` | agent-sales | sales:read, timeseries:read |
| `token-no-scope` | agent-restricted | profile:read |
| `token-beta` | agent-beta | sales:read |
| `token-all-scopes` | agent-eval | 全部读 scope |
| `token-admin` | admin | admin:read, admin:write |
| `token-owner` | owner | admin:read, admin:write（Owner 审核/熔断重置/HITL 直接执行） |

## MCP Gateway 启动

```bash
PLATFORM_MCP_AUTH_TOKEN=token-sales-read \
  uv run python -m core.context_gateway --transport stdio

uv run python -m core.context_gateway --transport sse --host 127.0.0.1 --port 8765
```

SSE 客户端必须发送 `Authorization: Bearer <access_token>`；stdio 令牌只能来自启动环境。

## 启动制品校验

生产启动会读取 `third_party/MANIFEST.yaml`，拒绝 `pending`、`registered_only`、`NONCOMPLIANT` 组件，并校验已 clone 项目 HEAD 与固定 commit 一致。离线检查可运行：

```bash
bash scripts/verify_offline.sh
```

## BI 问数与生产化（阶段 7）

- **健康检查**：`GET /api/v1/health` 无需鉴权，返回 `{"status":"ok","service":"admin-api"}`，供容器 healthcheck 与探活使用。
- **BI 端点**（受身份令牌与作用域约束，问数/下钻/读看板任意有效令牌可用，看板写操作要求 `admin:write`）：
  - `GET /api/v1/bi/status`：指标、维度、问数/看板计数与租户信息。
  - `POST /api/v1/bi/ask`：`{"question": "...", "dimensions": [...], "filters": [...], "chart_type": "auto", "as_of": "..."}`，返回图表类型、维度、过滤、结果行、provenance 与 `query_id`（`biq-*`）；问数记录写入 `PLATFORM_DATA_DIR/bi.db`。
  - `GET /api/v1/bi/queries?limit=`、`GET /api/v1/bi/queries/{query_id}`：按租户查询历史与详情。
  - `POST /api/v1/bi/queries/{query_id}/drill`：`{"dimension": "...", "row": {"region": "华东区"}}`，以行过滤 + 新维度下钻，记录 `parent_query_id`/`drill_dimension`。
  - `GET/POST /api/v1/bi/dashboards`、`GET/PUT/DELETE /api/v1/bi/dashboards/{id}`、`POST /api/v1/bi/dashboards/{id}/refresh`：看板 CRUD 与刷新，widget 逐项执行问数。
- **语义查询过滤与 limit**：`/api/v1/semantic/compile|query` 支持显式 `filters` 与 `limit`（默认 100，最大 1000），回放按计划中保存的过滤与 limit 重建并校验 `plan_hash`。
- **前端**：`/bi` 页面提供问数分析（ECharts 柱/线/饼图、KPI、表格）、查询历史、仪表盘、指标与维度目录；开发账号 `admin / admin123` 已带 `sales:read` 与 `timeseries:read`，登录即可使用。
- **OTLP 导出链路**：`OTEL_EXPORTER_OTLP_ENDPOINT` 设置后，Admin API 使用 OTLP gRPC（BatchSpanProcessor，`service.name=domain-data-platform.admin-api`）导出审计 span；生产配置非空但缺 OTLP exporter SDK 时 fail-closed。compose 中 `otel-collector` 接收 4317/4318，通过 `OTEL_BACKEND_ENDPOINT`（默认 `http://tempo:4318`）转发到 Tempo：

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4317
OTEL_BACKEND_ENDPOINT=http://tempo:4318
PLATFORM_GRAPHITI_LLM_API_KEY=<graphiti-llm-api-key>
```

- **compose 编排**：`docker compose --project-directory infra config -q` 校验配置；默认启动 `admin-api`、`web`、`otel-collector`，生产拓扑通过 `--profile production` 启用 `kafka`、`minio`、`qdrant`、`graphiti`、`falkordb`、`tempo`。`graphiti` 从 `third_party/graphiti` 本地构建（`pull_policy: never`），其余组件使用 `docker.1ms.run` 固定 tag 镜像；首次准备这些镜像需要联网，之后可按离线方式运行。前端容器由 `web/nginx.conf` 托管 SPA 并反代 `/api/` 到 `admin-api:8000`（`resolver 127.0.0.11` + 变量 `proxy_pass`，上游未就绪时 nginx 也能启动）。`infra/Dockerfile.api` 固定 `uv==0.11.33`、安装 OTLP exporter、本地 `third_party/fastmcp`（版本旁路 `2.3.1.dev20+77001c96`）与运行时 `httpx`，启动走 `.venv/bin/python -m uvicorn`；镜像构建依赖内网可达的阿里云 PyPI 镜像与 `docker.1ms.run`，慢时可重试。`docker compose build admin-api web` 与容器 smoke（admin-api `/api/v1/health`=200、web 首页 200）已验证；`production` profile 服务未在本地实测。
- **评测与验证**：`evaluations/runners/check_phase7.py` 已纳入 `scripts/verify_offline.sh` 第 4 步；浏览器 E2E 与未覆盖风险见 `docs/uncovered_risks.md` 阶段 7 小节。
