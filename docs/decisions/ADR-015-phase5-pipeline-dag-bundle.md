# ADR-015 阶段 5：连接器框架、声明式分层管线、DAG 调度与 CI/CD Bundle

## 背景

阶段 4 完成后，平台具备质量治理闭环，但数据接入与加工仍依赖各适配器与手工逻辑：没有声明式连接器定义、没有 ODS→DWD→DWS→DIM→ADS 分层管线与 expectations、没有跨管线 DAG 调度器，也没有可离线校验的发布包（CI/CD Bundle）。

## 决策

1. **连接器声明化（`config/connectors.yaml`）**：`ConnectorDefinition` 支持 `volume`（经 `VolumeStore` 按租户读取 JSON/JSONL）、`file`（限制在 `PLATFORM_PIPELINE_INPUT_DIR` 根目录内，拒绝绝对路径与 `..` 穿越）、`http`（GET JSON，支持 `records_path` 点路径与 `token_env` 注入 Bearer 令牌）。配置禁止直接存放 password/secret/token/api_key 等机密字段，只能引用 `*_env` 环境变量名；所有类型/配置错误在模型校验阶段 fail-closed。`ConnectorStore` 原子写回 YAML（临时文件 + `os.replace`），更新自动递增 `revision`；被管线引用的连接器禁止删除（`CONNECTOR_IN_USE`→409）。
2. **声明式分层管线（`config/pipelines.yaml`）**：`PipelineDefinition` 以有序 `layers` 声明 ODS/DWD/DWS/DIM/ADS（第一层必须为 ODS，层 `layer_id` 唯一），层通过 `source_layer`（缺省为上一层）形成管线内 DAG，可在层内 `join` 其他已计算层。变换步骤为封闭的判别联合类型：`select`/`rename`/`cast`/`filter`/`derive`/`dedup`/`aggregate`/`limit`/`join`；`derive` 仅允许确定性函数（constant/concat/coalesce/lower/upper/length/abs/multiply/divide/round/map），禁止隐式 `now()`。`expectations` 支持 `not_null`/`unique`/`range`/`regex`/`accepted_values`/`row_count`/`freshness`，`severity` 分 `fail`（失败使运行失败）与 `warn`（记录告警但运行成功）。`PipelineStore` 原子写回、更新自动递增 `version`、校验跨管线依赖存在且无环；被其他管线依赖的管线禁止删除（`PIPELINE_IN_USE`→409）。
3. **纯函数执行引擎与事务化物化**：`core/pipeline/engine.py` 的 `execute_pipeline` 在内存中按层计算并评估 expectations；仅当无 `fail` 级 expectation 失败时才在单个 SQLite 事务中整体替换该管线的全部物化表（`pipeline_table_meta` / `pipeline_table_rows`），否则运行标记 `failed` 且不覆盖既有物化表。物化表按 `(tenant, pipeline_id, layer_id)` 隔离，行按 `row_index` 确定性排序，`_ingested_at` 取 `logical_date`（无则取运行开始时间）保证可复现。
4. **幂等与运行持久化**：`PipelineRuntimeStore`（`PLATFORM_DATA_DIR/pipelines.db`，SQLite）持久化 `pipeline_runs`/`dag_runs`/`pipeline_table_meta`/`pipeline_table_rows`/`pipeline_bundles`/`pipeline_schedule_state`。带 `logical_date` 或显式 `idempotency_key` 的运行以 `(tenant, pipeline_id, idempotency_key)` 去重，重复请求返回既有运行而不重复执行；无幂等键的手工运行每次产生新运行。所有查询按租户隔离。
5. **expectations 接入质量闭环**：失败 expectation（含 warn）通过 `QualityService.record_expectation_alert` 写入 `QualityAlert`（新增 `AlertKind.expectation`，fail→critical，warn→warning），沿用质量告警处置与审计（`quality_expectation_alert`），不新建第二套告警存储。
6. **跨管线 DAG 与调度器**：`core/pipeline/dag.py` 提供依赖闭包与拓扑排序（缺依赖/成环抛 `PIPELINE_DAG_INVALID`，不存在抛 `PIPELINE_NOT_FOUND`）；`run_dag` 对请求管线补齐全部上游依赖后按拓扑序执行，上游未成功时下游标记 `SKIPPED` 并记录 `blocked_by`，DAG 最终状态为 failed/succeeded 并写 `pipeline_dag_run` 审计。`schedule` 使用标准 5 字段 cron（`core/pipeline/schedule.py`，支持 `*`/列表/范围/步长，day 与 weekday 按标准 OR/AND 语义），`scheduler_tick` 为外部触发的确定性 tick：按 `(tenant, pipeline_id)` 记录最后槽位，同槽位重复 tick 不重复执行；`scheduler_status` 输出 `next_run_at` 与 `last_slot`。UTC 时区不依赖系统 tzdata（Windows 兼容）。
7. **CI/CD Bundle**：`core/pipeline/bundle.py` 导出确定性 Bundle（`content = {connectors, pipelines, quality_rules}`，`manifest.checksum = sha256(canonical_json(content))` + 产物计数 + schema 版本），持久化到 SQLite 并写入 `PLATFORM_DATA_DIR/bundles/<bundle_id>.json`；`verify_bundle_document`/`verify_bundle_file` 重算校验和并重新校验三类文档模型，篡改或 schema 不兼容会列出 issues；提供 `python -m core.pipeline.bundle verify <file>` CLI 供 CI 断网校验，返回码 0/1。
8. **Admin API 与前端**：新增 `/api/v1/pipelines/*`（状态、定义 CRUD、单管线运行、DAG 运行/历史、调度状态/tick、物化表列表与预览、Bundle 导出/列举/详情/校验）与 `/api/v1/connectors/*`（CRUD、测试）；写操作需 `admin:write`，读操作需 `admin:read`；所有写/运行/拒绝写审计（`connector_upsert`/`connector_delete`/`connector_test`/`pipeline_upsert`/`pipeline_delete`/`pipeline_run`/`pipeline_dag_run`/`pipeline_scheduler_tick`/`bundle_create`/`bundle_verify`）。前端新增 `/pipelines` 页面（管线与运行 / 物化表 / 连接器 / 调度与 Bundle 四标签）与菜单项，仅调用 `/api/v1`。MCP 工具白名单保持冻结的 7 个工具。
9. **环境变量**：新增 `PLATFORM_PIPELINES_PATH`、`PLATFORM_CONNECTORS_PATH`、`PLATFORM_PIPELINE_INPUT_DIR`，登记于 `core/infra/env_keys.py` 与 `infra/.env.example`（与契约测试保持一致）。

## 备选方案

- 引入外部调度器/执行引擎（Airflow/Spark/DuckDB 等）或 SQL 引擎：离线约束与本地二进制不可得，且会绕过平台权限/审计边界；改用纯 Python 确定性引擎 + 可插拔连接器。
- 物化表用内存字典或直接写 JSON 文件：重启丢失、并发写不一致；改为 SQLite 事务替换按租户隔离。
- expectations 另建告警表：与阶段 4 质量告警割裂；改为复用 `QualityStore` 告警与审计，仅新增 `AlertKind.expectation`。
- 调度器内置后台线程：在开发/评测与多进程部署下不确定且难以复现；改为确定性 `tick` 端点 + 槽位状态幂等，由外部 cron/CI 或运维调用驱动。

## 后果

- 默认配置由 `config/pipelines.yaml` 与 `config/connectors.yaml` 声明；Admin 写接口会真实写回这两个文件，测试与评测必须隔离 `PLATFORM_PIPELINES_PATH`、`PLATFORM_CONNECTORS_PATH` 与 `PLATFORM_DATA_DIR`。
- 连接器目前覆盖 volume/file/http 三类真实读取路径；Airbyte 等重型外部连接器仍需后续本地构建制品接入，不在本阶段编造夹具。
- 调度器是 tick 驱动模型（无内嵌常驻调度进程、无分布式锁），生产部署需外部定时触发 `/api/v1/pipelines/scheduler/tick` 或由后续编排器周期调用。
- 后续阶段（阶段 6 多 Agent、阶段 7 BI 问数/看板）应直接读取物化表与管线状态，复用 `PipelineService`/`PipelineRuntimeStore`，不要另起执行或调度逻辑。
