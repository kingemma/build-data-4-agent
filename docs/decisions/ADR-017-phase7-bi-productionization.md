# ADR-017 阶段 7：BI 问数/钻取、生产组件编排与 OTLP 导出链路

## 背景

阶段 2 的语义层提供了确定性编译器、参数化 AST、受控执行与计划回放，阶段 6 补齐了 Agent、记忆与安全加固，但平台仍缺少面向业务人员的 BI 问数入口：没有自然语言问数持久化、图表自动推荐、指标下钻与可溯源结果，也没有可持久化的看板。同时 `infra/docker-compose.yml` 只有开发态基础服务，缺少 Kafka/MinIO/Qdrant/Graphiti/Tempo 等生产组件；审计的 OpenTelemetry 只接了 `InMemorySpanExporter` 与 debug collector，没有真实 OTLP 导出链路。前端也从未做过真实浏览器 E2E，干净机离线重建仍缺 `opencv-python-headless` wheel。

## 决策

1. **BI 数据模型与持久化（`core/bi/`）**：`models.py` 定义 `BiChartType`（`table`/`bar`/`line`/`pie`/`kpi`）、`BiFilter`、`BiWidget`、`BiDashboard`、`BiQueryRecord`（ID 前缀 `biq-*`）；`store.py` 的 `BiStore` 使用 `PLATFORM_DATA_DIR/bi.db` 的 SQLite（表 `bi_queries`/`bi_dashboards`），所有读写按租户隔离，跨实例重载保持数据。
2. **问数复用受控语义查询**：`BiService.ask` 只调用 `GatewayService.run_semantic_query`，复用视图/资产 ACL、列 mask、行/列策略、provenance、计划持久化与回放哈希；不新增第二条查询执行路径。问数记录持久化问题、指标、维度、过滤、图表类型、结果行、provenance 与计划 ID，支持按租户列出与读取单条；跨租户读取返回 `BI_QUERY_NOT_FOUND`。
3. **图表自动推荐与显式覆盖**：`chart_type="auto"` 时无维度→`kpi`、包含 `day` 维度→`line`、其余→`bar`；显式图表类型必须属于枚举，否则 `INVALID_PARAMETER`；空问题返回 `BI_QUESTION_REQUIRED`；非法维度/过滤沿用编译器的 `DIMENSION_NOT_FOUND`/`JOIN_PATH_NOT_FOUND`/`AST_LIMIT_*`。编译器新增显式 `filters` 与 `limit`（默认 100，上限 1000），`GatewayService.compile_semantic_query`/`run_semantic_query` 透传，`replay_semantic_plan` 从存储计划重建过滤与 limit，回放 `plan_hash` 一致。
4. **指标下钻**：`BiService.drill` 以父查询问题 + 选中行过滤 + 新维度生成子查询，记录 `parent_query_id` 与 `drill_dimension`；维度为空返回 `BI_DRILL_DIMENSION_REQUIRED`，与父维度相同返回 `BI_DRILL_DIMENSION_INVALID`，父查询不存在或跨租户返回 `BI_QUERY_NOT_FOUND`。审计记录 `bi_ask`/`bi_drill`/`bi_dashboard_upsert`/`bi_dashboard_delete`/`bi_dashboard_refresh`，被 scope 拒绝的问数同样写 `deny` 审计。
5. **仪表盘**：`BiDashboard` 含名称、描述、revision 与 widget 列表（`widget_id` 唯一、`question` 必填、可选维度/过滤/`as_of`/图表类型）；创建/更新/删除仅允许 `admin:write`（任意有效令牌可读与刷新），刷新逐个 widget 执行问数并返回结果；校验失败返回 `ContractViolationError`；跨租户返回 `BI_DASHBOARD_NOT_FOUND`。
6. **Admin API 与前端**：新增无鉴权 `GET /api/v1/health`（`{"status":"ok","service":"admin-api"}`，供容器 healthcheck 与部署探活）；新增 `GET /api/v1/bi/status`、`POST /api/v1/bi/ask`、`GET /api/v1/bi/queries`、`GET /api/v1/bi/queries/{id}`、`POST /api/v1/bi/queries/{id}/drill`、`GET/POST /api/v1/bi/dashboards`、`GET/PUT/DELETE /api/v1/bi/dashboards/{id}`、`POST /api/v1/bi/dashboards/{id}/refresh`。前端新增 `/bi`（`BiView.vue` 四标签：问数分析/查询历史/仪表盘/指标与维度目录，`BiChart.vue` 使用 ECharts 渲染柱/线/饼图，KPI/表格降级），仅调用 `/api/v1`。开发账号 `admin` 扩展出 `sales:read` 与 `timeseries:read`，使本地登录后可直接使用 BI 页面；`config/users.json` 与 `docs/runbook.md` 同步。
7. **真实 OTLP 导出**：`core/governance/audit.py` 新增 `configure_otel`/`configure_production_otel`（要求 `opentelemetry-exporter-otlp-proto-grpc`，`http://` 端点显式 `insecure=True`，缺 SDK/空端点 fail-closed）与 `configure_otel_from_env`（未配置端点返回 `None`，不覆盖已有 provider）。`core/infra/factory.py` 在开发/生产装配时按 `OTEL_EXPORTER_OTLP_ENDPOINT` 启用 `BatchSpanProcessor` OTLP gRPC 导出（`service.name=domain-data-platform.admin-api`）。`tests/test_phase7_bi.py` 用本地 gRPC `TraceServiceServicer` 真实收到 span；`infra/otel-config.yaml` 增加 4318 与 `otlphttp` exporter，经 `OTEL_BACKEND_ENDPOINT` 转发到 Tempo；新增 `infra/tempo-config.yaml`。
8. **完整 compose 编排**：`infra/docker-compose.yml` 重写：`admin-api` 注入生产组件环境变量与 `OTEL_EXPORTER_OTLP_ENDPOINT`（默认 `http://otel-collector:4317`）并配置 `/api/v1/health` healthcheck；`web` 依赖 `admin-api` 健康后启动并带 healthcheck；`otel-collector` 使用 `docker.1ms.run/otel/opentelemetry-collector:0.115.0`（可配置 tag）并暴露 4317/4318；`production` profile 包含 `kafka`/`minio`/`qdrant`/`graphiti`/`falkordb`/`tempo`，全部使用 `docker.1ms.run` 固定 tag 或本地 build（`graphiti` 构建 `third_party/graphiti`，`pull_policy: never`）。`infra/Dockerfile.web` 补充 `web/nginx.conf` 与 `nginx:alpine` 基础镜像，新增 `web/nginx.conf`（用 Docker 内置 DNS `resolver 127.0.0.11` + 变量 `proxy_pass $admin_api_upstream$request_uri` 反代 `admin-api:8000`，SPA fallback）；`infra/Dockerfile.api` 复制 `config/`，固定安装 `uv==0.11.33`（阿里云镜像会解析到缺 `uv sync` 的旧版 0.1.12），在 `uv sync --frozen` 后通过阿里云镜像安装 OTLP gRPC exporter、复制并安装 `third_party/fastmcp`（`UV_DYNAMIC_VERSIONING_BYPASS=2.3.1.dev20+77001c96`，避免 slim 镜像无 git 导致构建失败）以及运行时需要的 `httpx>=0.28,<1`，启动命令改为 `.venv/bin/python -m uvicorn core.admin_api.app:app --host 0.0.0.0 --port 8000`（避免 `uv run` 重新同步/裁剪环境）。镜像构建后实测容器运行：admin-api `/api/v1/health` 返回 200，web nginx 返回首页 HTML。
9. **环境变量与离线约束**：新增 `OTEL_BACKEND_ENDPOINT`、`PLATFORM_GRAPHITI_LLM_API_KEY` 登记于 `core/infra/env_keys.py` 与 `infra/.env.example`；Docker 基础镜像统一 `docker.1ms.run`，pip/uv 走阿里云镜像，compose 不写 version 字段；`verify_offline.sh` 里程碑循环加入 `phase7`。

## 备选方案

- 为 BI 另写 SQL 查询路径：会绕开语义层 ACL、列 mask 与计划回放；改为复用 `run_semantic_query`。
- 问数/看板只放内存：进程重启丢失、无法审计回放；改为 SQLite `bi.db` 按租户隔离持久化。
- 图表类型固定返回表格：不符合 BI 使用场景；改为 `auto` 按维度推导，保留显式覆盖与校验。
- OTLP 未配置时强制启用/覆盖 provider：会破坏离线评测与测试注入；改为端点为空则返回 `None`，生产显式配置时 fail-closed。
- 把 Graphiti 等镜像写进默认启动：无 profile 时不应拉起重型组件；改为 `production` profile 显式启用。

## 后果

- 问数与看板写入 `PLATFORM_DATA_DIR/bi.db`，测试/评测必须隔离 `PLATFORM_DATA_DIR`；`config/users.json` 的 `admin` scopes 变化影响依赖 scope 集合的测试，已全量复跑通过。
- `infra/Dockerfile.api` 在 `uv sync --frozen` 后额外从阿里云镜像安装 OTLP exporter、本地 `third_party/fastmcp`（版本号固定为当前 MANIFEST commit 对应的 `2.3.1.dev20+77001c96`，若升级 fastmcp commit 需同步该变量）与 `httpx`；`httpx` 目前位于 `pyproject.toml` 的 dev 依赖组但运行时检索/连接器需要，后续应移入主依赖并更新 `uv.lock`。镜像构建依赖 `docker.1ms.run` 与阿里云 PyPI 镜像，当前网络下可能较慢或偶发 EOF/超时，需要重试。
- `docker compose --project-directory infra build admin-api web` 与容器 health/首页 smoke 已验证；但 `production` profile 镜像（Kafka/MinIO/Qdrant/FalkorDB/Tempo/Graphiti）与 Graphiti 真实 LLM 联调未在本地实测，Graphiti 需要注入 `PLATFORM_GRAPHITI_LLM_API_KEY`；`otel-collector` 镜像未单独构建/联调 Tempo；真实浏览器 E2E 仅覆盖本地开发服务器与密码登录，详见 `docs/uncovered_risks.md` 阶段 7 小节。
- 干净机离线重建仍受 `opencv-python-headless` wheel 缺失阻塞，不得宣称离线重建通过；Admin API 镜像的完整离线重建还依赖本地缓存上述构建期网络依赖。
