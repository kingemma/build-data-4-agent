# 项目交接：build-data-4-agent

生成日期：2026-12-06。依据 `docs/handoff-first.md:1-33` 编写；所有结论尽量给出 `文件路径:行号` 或 commit hash，无法从仓库验证的内容明确标注“待确认”。

## 1. 一句话现状

**部分可运行**：开发/离线评测链路已完整跑通（`bash scripts/verify_offline.sh` 输出 `ALL OFFLINE CHECKS PASSED`，末行见 `scripts/verify_offline.sh:57`），生产形态仍不能宣称完成；卡点是评测指标未跨进程汇聚、组件二进制/工具链、干净机断网重建、Docker 本地镜像、浏览器 E2E 与外部许可核实（`docs/uncovered_risks.md:137-142`）。

[更新: 2026-12-14] 上述卡点中「评测指标未跨进程汇聚」已由 `core/governance/metrics_store.py:113` 的持久化 store 解决；`docker compose --project-directory infra build web / admin-api` 两个镜像已真实构建成功，基础镜像改用 `docker.1ms.run`、Python 依赖走阿里云 PyPI 镜像；代码审计列出的 6 项运行时缺口与 Windows 下 `clone_third_party.sh` 失败也已修复（详见文末「已解决」）。剩余卡点：组件二进制/工具链、干净机断网重建、真实 OTel/Graphiti 联调、浏览器 E2E、外部许可核实。`bash scripts/verify_offline.sh` 复跑仍输出 `ALL OFFLINE CHECKS PASSED`（末行现为 `scripts/verify_offline.sh:58`，133 项 pytest）。

## 2. 目标与进度

**本轮目标**：按 `docs/handoff-first.md:1-4` 产出可交接的现状说明；项目总目标见 `README.md:3-4`（把多源数据统一为可信上下文，经 MCP Context Gateway 供 Agent 消费），硬性约束见 `领域数据工程化平台.md:7-13`。

**已完成**

- M0–M3 主体功能已落地：契约冻结、事件归一、MCP 网关、语义层、压缩器、Admin API、评测看板等（`README.md:8-43`）。
- P0–P5 的 13 项纯代码风险已关闭：生产 OIDC fail-closed、身份来源、SSE 中间件、错误刷新/降级、OTLP、Graphiti 工厂、登录审计与锁定、前端时间轴与数据源管理、按需加载、注入防护与配置热重载（`docs/uncovered_risks.md:112-128`）。
- 语义层与策略编辑闭环已落地：`SemanticsView.vue` 可编辑展示字段并查看血缘，`PoliciesView.vue` 可增删改策略；`PUT /api/v1/metrics` 与 `PATCH /api/v1/policies` 真实写回 YAML（`docs/uncovered_risks.md:130-135`；`core/admin_api/app.py:162-176`、`core/admin_api/app.py:200-212`）。
- 本次执行 `bash scripts/verify_offline.sh` 通过：12 项 MANIFEST commit 校验、禁公网扫描、91 项 pytest、M0–M3 评测、前端离线构建全部通过（`scripts/verify_offline.sh:10-57`）。
- [更新: 2026-12-14] 阶段 0–1 能力已落地并接线：跨进程指标持久化、策略接入运行时鉴权、开发态持久化 store、Admin 租户边界与身份管理、统一资产目录（`core/catalog/`）、列级血缘（`semantics/mappings.yaml` 的 `asset_ref`）、运行时行列策略与 OBO、Agentic Tracing v2、pnpm 11；随后按 12 能力域审计结论修复 6 项运行时缺口（资产目录 ACL、列 mask、OBO 签发、MCP 令牌撤销、前端接入阶段 1 接口、Docker 构建配置），并修复 `scripts/clone_third_party.sh` 的 Windows 长路径/非法路径问题。新增 8 项测试，现为 133 passed。

**未完成（按优先级排序）**

1. [更新: 2026-12-14 已解决，原始描述保留便于回溯，结论见文末「已解决」] 评测指标跨进程未汇聚：运行器把观测写入各自 gateway 的 `MetricsRegistry`，Admin API 使用另一份 registry，fresh server 的 `GET /api/v1/evaluations` 五项 `value` 为 `null`、`observation_count` 为 0（`core/governance/evaluation_metrics.py:36-50`；`core/context_gateway/server.py:116`；`evaluations/runners/check_m3.py:86-94`；`core/admin_api/app.py:234-237`）。
2. 组件二进制/工具链阻塞：MANIFEST 中 VideoPipe / mcp-toolbox / airbyte / kafka / minio / qdrant / opentelemetry-collector 状态仍为 `cloned`，生产启动制品校验只允许 `installed_editable` / `built` / `checked_out`（`third_party/MANIFEST.yaml:52-128`；`core/infra/artifacts.py:26-49`；`docs/uncovered_risks.md:138`）。
3. 干净机离线重建未验证：`vendor/wheels` 缺 `opencv-python-headless` wheel（`docs/uncovered_risks.md:139`）。
4. Docker 基础镜像仍为远程镜像；真实 OTel Collector→后端链路与 Graphiti 服务未联调（`docs/uncovered_risks.md:140`；`infra/docker-compose.yml:20-27`）。[更新: 2026-12-14] 基础镜像已部分收口：`infra/Dockerfile.api:1` 与 `infra/Dockerfile.web:25` 改用 `docker.1ms.run`，`pip`/`uv` 走阿里云 PyPI 镜像，`Dockerfile.web` 已复制 `pnpm-workspace.yaml`，两个镜像 `docker compose build` 实测通过；`node:22-alpine` 与 `otel/opentelemetry-collector` 仍为远程镜像，OTel/Graphiti 联调仍未做。
5. 浏览器端 E2E 未做；`README.md:89-101` 的“已知限制”部分已被 `docs/uncovered_risks.md:112-135` 取代，存在阅读歧义。
6. PRD §12 R1–R6 外部许可/协议核实未完成（`领域数据工程化平台.md:675-688`；`docs/licenses.md:1-20`）。
7. [更新: 2026-12-15] **阶段 2–7 仍未实现**：本体与语义编译（仅保留 `Entity`/`Metric`/`FieldMapping` 基础模型，无确定性语义编译器、指标视图/维度与新建版本闭环）、真实向量检索（Qdrant 检索仍为 `[0.0]` 占位，Volume/vus/OpenCUA 为桩，缺检索评测集）、质量引擎（5 类规则、5 种漂移方法、告警、质量 fact 拦截、治理 Agent 与质量 UI）、声明式管线/DAG（连接器框架、ODS/DWD/DWS/DIM/ADS 声明式管线、DAG 调度器、CI/CD bundle）、多 Agent 与四层记忆（子 Agent、流水线、`workspace_rule`、Owner 审核与安全加固 AST LIMIT/HITL/双引擎）、BI 问数与钻取、完整 compose 服务与 OTLP exporter（目前仅 debug）、离线重建缺 `opencv-python-headless` wheel、浏览器 E2E。以上为后续阶段范围，本轮未实现、未验证；验收标准以 `领域数据工程化平台.md` 与 `docs/architecture.md` 为准，禁止以夹具/硬编码/内存数组作为交付形态。

## 3. 关键决策与理由

- **Agent 只调用 MCP Context Gateway，权限边界自建**：`ADR-001` 冻结契约、拒绝 `execute_sql`、scope 由服务端映射、拒绝也写审计（`docs/decisions/ADR-001-M0-boundary.md:12-21`）。排除方案：直接接 Airbyte+Kafka、用 Postgres 只读事务当边界、让 Agent 传 scope（`docs/decisions/ADR-001-M0-boundary.md:25-29`）。
- **语义口径版本化**：`semantics/metrics.yaml:2-4` 明确“口径变更必须升 metric_urn 版本号，禁止原地覆盖”；`SemanticRepository.update_metric()` 拒绝修改 `metric_urn/kind/entity_type/aggregation/field`（`core/semantic_layer/repository.py:76-96`）。排除方案：原地覆盖口径定义（破坏血缘与历史可比性）。
- **生产 fail-closed**：`RuntimeConfig.validate()` 要求生产显式配置审计库、Kafka、MinIO、Qdrant、Graphiti、OTLP、OIDC，并校验本地 SDK（`core/infra/config.py:60-94`）。排除方案：生产继续用内存、改用 Postgres/本地文件、缺 SDK 自动回夹具（`docs/decisions/ADR-006-P1-persistence.md:14-18`）。
- **身份由可信传输层注入 + 双登录**：MCP 工具契约移除 `auth_token`；stdio 从环境读令牌，SSE 用 Bearer 中间件注入（`docs/decisions/ADR-005-P0-identity-boundary.md:9-13`；`core/context_gateway/transport.py:31-64`）。本地密码登录使用 PBKDF2 + 1 小时 JWT，生产必须配外部用户库与强密钥（`docs/decisions/ADR-011-password-and-oidc-login.md:9-25`）。排除方案：Agent 传 token、IdP ROPC、长期 API Key（`docs/decisions/ADR-011-password-and-oidc-login.md:16-20`）。
- **本地 clone + 固定 commit，禁止公网安装/拉取**：PRD 要求所有集成组件从 `third_party/` 本地副本构建（`领域数据工程化平台.md:7-13`、`291-314`）；`verify_offline.sh` 扫描 `pip install <集成组件名>`、`docker pull`、`@latest`（`scripts/verify_offline.sh:31-40`）。排除方案：联网 clone、远程镜像、用夹具冒充真实组件（`docs/decisions/ADR-009-P4-local-components-blocked.md:22-26`）。
- **前端零新依赖按需加载**：Element Plus 通过 `web/src/element-plus.ts:1-70` 手动组件级注册；ECharts 由 `web/vite.config.ts:12-21` 拆为独立 chunk。排除方案：`unplugin-vue-components`（离线缓存缺元数据，历史报错见第 6 节；上手前不得联网安装，除非用户重新授权）。

## 4. 代码地图

| 文件/模块 | 职责 | 改动风险点 |
|---|---|---|
| `README.md:8-101` | 当前状态、快速开始、目录与已知限制 | `89-101` 部分限制已过时；以 `docs/uncovered_risks.md:112-135` 为准 |
| `领域数据工程化平台.md:7-13,291-314,491-501,675-688` | PRD 硬约束、组件规则、前端边界、R1–R10 | 改动需同步 ADR 与验收脚本；`491-501` 禁止前端直连 DB/MCP/对象存储 |
| `docs/uncovered_risks.md:112-145` | 当前权威风险状态 | 旧章节仍保留历史描述，新增结论应追加新小节而非覆盖 |
| `contracts/`（`docs/architecture.md:22`） | JSON Schema 与 MCP 工具白名单 | 已冻结；变更需契约版本与评测同步（`README.md:12-13`） |
| `semantics/metrics.yaml:1-4`、`core/semantic_layer/repository.py:19,76-117` | 指标/实体/映射声明与受控编辑 | 口径字段禁止原地改；写 YAML 使用临时文件 + `os.replace` |
| `core/semantic_layer/resolver.py:27-35` | 查询到指标 URN、受控聚合、血缘 | 关键词别名匹配，未接向量检索（`README.md:93`） |
| `core/context_gateway/server.py:83-119` | gateway 装配、生产/开发运行时分支 | `server.py:116` 每次装配新建 `MetricsRegistry`，评测数据不跨进程；[更新: 2026-12-14] 现由 `server.py:119` 的 `metrics_store_from_env()` 持久化汇聚，且 `server.py:100` 用 `PolicyAwarePayloadStore` 统一包装 payload store，新增存储实现必须让三类压缩器与 resolver 共用同一包装实例 |
| `core/context_gateway/transport.py:31-86` | stdio/SSE 身份注入 | SSE 真实跨进程会话与恢复未验证（`docs/decisions/ADR-008-P3-mcp-transport.md:20-24`） |
| `core/admin_api/app.py:63-242` | 16 个 `/api/v1` 端点、模块级 `app` | `app.py:242` 导入即创建 app；写接口必须隔离测试路径，避免污染仓库 YAML；[更新: 2026-12-14] 现为 28 个端点（`app.py:36-472`）：新增 `POST /api/v1/auth/obo`、`PATCH /api/v1/assets/{full_name}/scopes` 等，鉴权依赖抽为 `_extract_token` / `_authorize_token`（`app.py:60-90`） |
| `core/governance/policy_store.py:25-70` | 策略默认与原子写回 | 文件不存在时返回内存默认；首次 PATCH 才落盘（`policy_store.py:31-35`） |
| `core/governance/evaluation_metrics.py:27-50` | 五项评测指标汇总 | 纯内存 registry，fresh server 指标为 `null`（第 2 节未完成项 1）；[更新: 2026-12-14] 该项已解决，观测改由 `core/governance/metrics_store.py:113` 按环境选择持久化后端 |
| `core/identity.py:117-127,175-178,228-238,330-335` | 本地 JWT、用户库、OIDC、身份选择 | 生产密钥/用户库缺失即失败；只改变量名相关逻辑，不写真实值 |
| `core/infra/config.py:20-94`、`core/infra/artifacts.py:16-49` | 生产配置校验与启动制品校验 | 缺配置/SDK/MANIFEST 状态非白名单直接拒绝启动 |
| `web/src/api/client.ts:50-150` | 统一 API 层与 Bearer 注入 | 错误详情来自后端 `detail`；新增接口必须带 authHeaders |
| `web/src/views/*.vue`、`web/src/router/index.ts:4-29` | 五个管理页 + 登录/回调 + 路由守卫 | 页面必须完整交互，不接受 demo/占位；登录态来自 `sessionStorage`（`web/src/auth.ts:37-43`）；[更新: 2026-12-14] 现为六个管理页（新增 `AssetsView.vue`），`web/src/api/client.ts:1-255` 已接入 assets / data-policies / traces-v2，`TracesView.vue` 消费 v2 |
| `scripts/verify_offline.sh:10-57`、`scripts/dev_up.sh:7-12` | 离线校验与本地全栈启动 | `verify_offline.sh:51-55` 在无 node 时走 `cmd.exe` 回退；`dev_up.sh` 本次未执行；[更新: 2026-12-14] `scripts/clone_third_party.sh` 增加 Windows `core.longpaths` / `core.protectNTFS` 处理与残留仓库 RESTORE，改动该脚本前先读文末「已解决」小节 |
| `third_party/MANIFEST.yaml:8-128` | 固定 commit、构建命令与状态 | `52-128` 多项仍为 `cloned`；禁止直接改 clone 源码（`docs/runbook.md:37-39`） |

## 5. 运行与验证

**依赖与环境**

- Python `>=3.11,<3.13`（`pyproject.toml:6`）；前端依赖与脚本见 `web/package.json:6-23`。
- 本次通过 `command -v uv && command -v pnpm && command -v node` 与 `ls -d .venv` 确认工具链可用（输出未写入仓库，可复现）；`uv sync` 与 `pnpm install --offline` 本次未重新执行，状态待确认。
- README 给出的安装命令：`uv sync`、前端 `pnpm install --offline`（`README.md:47-59`；`docs/runbook.md:14-20`）。

**启动命令（可直接复制）**

```bash
uv run uvicorn core.admin_api.app:app --port 8000
uv run python -m core.context_gateway --transport sse --host 127.0.0.1 --port 8765
PLATFORM_MCP_AUTH_TOKEN=<token> uv run python -m core.context_gateway --transport stdio
cd web && pnpm dev
bash scripts/dev_up.sh
```

来源：`docs/runbook.md:22-26`、`docs/runbook.md:119-128`、`core/context_gateway/__main__.py:18-34`、`scripts/dev_up.sh:7-12`。`<token>` 需按环境注入，不写具体值。

**测试与构建命令（可直接复制）**

```bash
.venv/Scripts/python.exe -m pytest -q
pnpm --dir web --offline build
bash scripts/verify_offline.sh
```

**已验证到哪一步**

- `.venv/Scripts/python.exe -m pytest -q`：`91 passed, 1 warning in 116.40s`（warning 来自 `third_party/graphiti/.../search_interface.py:22`，见第 6 节）。
- `pnpm --dir web --offline build`：`vue-tsc --noEmit && vite build` 通过；产物 `index--EGltifl.js` 497.67 kB、`echarts-69QT1562.js` 456.25 kB，无 500 kB 告警。
- `bash scripts/verify_offline.sh`：12 项 commit 校验 OK、禁公网扫描无输出、91 pytest 通过、M0–M3 全部 `[PASS]`、前端构建通过，最后输出 `ALL OFFLINE CHECKS PASSED`（`scripts/verify_offline.sh:10-57`）。
- 校验后 `git status --short` 与校验前一致；`config/policies.yaml` 仍不存在（策略文件在首次 PATCH 时才创建，`core/governance/policy_store.py:31-35,72-77`）。
- [更新: 2026-12-14] `.venv/Scripts/python.exe -m pytest -q`：`133 passed, 2 warnings`（新增 8 项覆盖资产 ACL、列 mask、OBO 签发、MCP 撤销）；`bash scripts/verify_offline.sh` 复跑输出 `ALL OFFLINE CHECKS PASSED`（12 项 MANIFEST commit 校验、禁公网扫描、133 pytest、M0–M3 全 `[PASS]`、`pnpm --dir web build` 含 `vue-tsc --noEmit`）；`docker compose --project-directory infra config -q` 及 `build web` / `build admin-api` 均成功；`bash scripts/clone_third_party.sh` 12 个组件 `7 OK + 5 CLONED`。

**未验证**

- 全新环境的 `uv sync` / `pnpm install --offline`；`bash scripts/build_third_party.sh`；`bash scripts/dev_up.sh`。
- 浏览器 E2E、真实 MCP 客户端跨进程握手/会话恢复、生产环境变量 + 真实 Kafka/MinIO/Qdrant/Graphiti/OTel Collector 启动、断网命名空间全量重建（`docs/uncovered_risks.md:137-142`）。[更新: 2026-12-14] 已补验：`docker compose build` 两个镜像、`scripts/clone_third_party.sh` 全量 clone、`bash scripts/verify_offline.sh`；`bash scripts/dev_up.sh`（含 `build_third_party.sh`）仍未执行。

## 6. 已知问题与坑

- **根目录 Glob/Grep 会被断链目录打断**：报错原文 `rg: .\vendor\npm\.pnpm-store\...\@esbuild\aix-ppc64: IO error ... 系统找不到指定的路径。(os error 3)`，同类还涉及 `rollup`、`fsevents` 与 `web/node_modules`。触发条件：从仓库根用 Glob/Grep 扫描全部目录。临时规避：把搜索限定到 `docs/`、`core/`、`web/src/`，列目录用 `ls`。根因推测：pnpm 离线缓存保留跨平台可选依赖目录，Windows 上部分路径不存在；本次会话观察，仓库无日志文件。
- **`unplugin-vue-components` 离线安装失败**：报错原文（来自上次会话上下文，仓库无日志，复现待确认）`ERR_PNPM_UNEXPECTED_STORE`；加 `--store-dir ../vendor/npm/.pnpm-store` 后为 `ERR_PNPM_NO_OFFLINE_META Failed to resolve unplugin-vue-components@latest`。规避方式：零依赖手动注册 Element Plus（`web/src/element-plus.ts:1-70`；`docs/uncovered_risks.md:126,141`）。根因推测：离线缓存缺该包元数据；联网安装需用户重新授权。
- **系统 Python 跑 pytest 报 `TypeError: Client.__init__() got an unexpected keyword argument 'app'`**（来自上次会话上下文，仓库无日志，复现待确认）。触发条件：系统 `fastapi 0.110` / `starlette 0.36.3` / `httpx 0.28.1` 组合。规避方式：始终用 `.venv/Scripts/python.exe -m pytest -q`。
- **pytest 有 1 条既有 warning**：`PydanticDeprecatedSince20: Support for class-based config is deprecated`，位置 `third_party/graphiti/graphiti_core/driver/search_interface/search_interface.py:22`。规避方式：忽略；不得直接修改 clone 源码，补丁需放 `third_party/patches/`（`docs/runbook.md:37-39`）。
- **生产缺配置/SDK 会直接失败**：报错原文 `生产环境缺少必需配置: ...`、`生产环境缺少本地组件 SDK: ...`（`core/infra/config.py:79-94`），以及 `生产启动制品校验失败: ...`（`core/infra/artifacts.py:46-49`）。触发条件：`PLATFORM_ENV=production` 且配置或 MANIFEST 状态不合规。规避方式：补齐配置/本地 SDK/构建产物，不要退回内存夹具。
- **开发静态令牌不可用于生产**：`X-Auth-Token` 仅为本地兼容入口（`docs/runbook.md:107`）；生产必须 Bearer（`core/context_gateway/transport.py:41-47`）。

## 7. 下一步行动

1. [更新: 2026-12-14 已完成，原始条目保留便于回溯，证据见文末「已解决」] **打通评测观测到 Admin API**：改 `core/governance/evaluation_metrics.py:27-50` 与 `core/context_gateway/server.py:116`，让 `core/admin_api/app.py:234-237` 读到持久化观测。可选项：A. 观测写入审计/独立表（推荐，跨进程可靠）；B. 启动时从评测结果文件导入（简单但依赖文件位置）。验收标准：新起 Admin API 后用 admin Bearer 调 `/api/v1/evaluations`，五项 `value` 均为 `[0,1]` 内数字且 `observation_count >= 5`，并补 pytest 覆盖。
2. **补齐干净机离线依赖**：处理 `vendor/wheels` 缺 `opencv-python-headless` wheel（`docs/uncovered_risks.md:139`）。验收标准：在断网/新 venv 中完成依赖安装，并执行 `bash scripts/verify_offline.sh` 输出 `ALL OFFLINE CHECKS PASSED`。
3. **产出本地组件制品并解除生产校验阻塞**：按 `third_party/MANIFEST.yaml:52-128` 的 `build` 命令执行 `scripts/build_third_party.sh:19-27`，把相关状态推进到 `built` / `installed_editable` / `checked_out`。验收标准：`core/infra/artifacts.py:16-49` 在 `PLATFORM_ENV=production` 下不再抛 `ComponentUnavailableError`，且 `bash scripts/dev_up.sh:7-12` 以 `--pull never` 启动成功。
4. **补浏览器 E2E**：以 `web/src/router/index.ts:4-29` 的路由与 `web/src/auth.ts:45-80` 的登录为入口，覆盖五页、数据源 CRUD、指标编辑、策略保存。可选项：A. 用本地 OIDC stub + 密码登录做真实浏览器测试（推荐）；B. 只跑组件级测试（不足以验收）。验收标准：真实浏览器无 console error，关键写操作后刷新页面数据保持。
5. **关闭 R1–R6 外部核实**：逐项记录 `领域数据工程化平台.md:675-688` 与 `docs/licenses.md:1-20` 的结论。验收标准：每项有书面结论与许可证文件链接，未通过的项保持阻塞标记。
6. [更新: 2026-12-15] **阶段 2–7 待实现**（尚未开工）：本体与语义编译、真实向量检索、质量引擎、声明式管线/DAG、多 Agent 与四层记忆、BI 问数、完整 compose 与浏览器 E2E；详见第 2 节未完成项 7。每项须按交付标准同时补齐数据模型 + 持久化 + API + 前端 + 治理接入 + 测试 + 文档 + 评测项，不以夹具或内存数组交付。

## 8. 接手须知

- **不能碰**：`third_party/` clone 源码（`docs/runbook.md:37-39`、`领域数据工程化平台.md:313`）；`contracts/` 冻结契约（`README.md:12-13`）；`semantics/metrics.yaml:2-4` 的口径原地覆盖；`.codebuddy/` 项目数据目录（用户全局约定，非仓库文件）。
- **密钥与环境变量（只列变量名，不列值）**：身份/认证见 `core/identity.py:117-127,175-178,228-238,330-335`、`core/auth_context.py:34`、`core/context_gateway/transport.py:60`：`PLATFORM_ENV`、`PLATFORM_OIDC_ISSUER`、`PLATFORM_OIDC_AUDIENCE`、`PLATFORM_OIDC_JWKS_URL`、`PLATFORM_OIDC_ALGORITHMS`、`PLATFORM_OIDC_SCOPE_CLAIM`、`PLATFORM_OIDC_TENANT_CLAIM`、`PLATFORM_OIDC_CLIENT_SECRET`、`PLATFORM_USER_STORE`、`PLATFORM_PASSWORD_JWT_SECRET`、`PLATFORM_LOCAL_TOKEN_ISSUER`、`PLATFORM_LOCAL_TOKEN_AUDIENCE`、`PLATFORM_LOCAL_TOKEN_TTL`、`PLATFORM_MCP_AUTH_TOKEN`。
- **基础设施环境变量**：`core/infra/config.py:39-53`：`PLATFORM_AUDIT_DATABASE_URL`、`PLATFORM_KAFKA_BOOTSTRAP`、`PLATFORM_KAFKA_TOPIC`、`PLATFORM_MINIO_ENDPOINT`、`PLATFORM_MINIO_ACCESS_KEY`、`PLATFORM_MINIO_SECRET_KEY`、`PLATFORM_MINIO_SECURE`、`PLATFORM_QDRANT_URL`、`PLATFORM_GRAPHITI_URL`、`OTEL_EXPORTER_OTLP_ENDPOINT`。
- **前端环境变量**：`web/src/auth.ts:5-10`：`VITE_OIDC_AUTHORITY`、`VITE_OIDC_CLIENT_ID`、`VITE_OIDC_AUDIENCE`、`VITE_OIDC_SCOPE`、`VITE_OIDC_REDIRECT_URI`、`VITE_OIDC_AUTHORIZE_URL`；另见 `docs/runbook.md:99-105`。
- **本地用户库**：`config/users.json` 仅开发/评测使用，生产必须挂载外部用户库（`docs/runbook.md:78`；`docs/decisions/ADR-011-password-and-oidc-login.md:25`）。不要在本文件写入任何 token、密码或密钥值。
- **外部依赖位置**：`third_party/MANIFEST.yaml:8-128`（本地 clone 与固定 commit）、`vendor/wheels`、`vendor/npm/.pnpm-store`（离线缓存）、`docs/licenses.md:1-20`（许可证汇总）。
- **Git 基线**：当前分支 `main`，HEAD 与 `origin/main` 同为 `2a5ca94 Initial commit`；`git diff main...HEAD` 为空。工作区只有 `README.md` 被修改（`+100/-1`），其余 `adapters/`、`core/`、`docs/`、`web/` 等目录及根目录 `handoff.md` 均未跟踪。提交前先确认是否要把这些目录纳入版本控制。[更新: 2026-12-14] 该基线已过时：HEAD 与 `origin/main` 现为 `48125d9 feat: extend data governance control plane and upgrade pnpm 11`（`8a97c6a..48125d9 main -> main`）；本轮 6 项修复、clone 脚本修复与交接更新尚未提交，工作区有 16 个已修改文件与 6 个新文件（含 `core/governance/payload_mask.py`、`web/src/views/AssetsView.vue` 及 4 个新测试）。
- **相关文档**：`README.md:1-101`、`领域数据工程化平台.md:1-720`、`docs/architecture.md:1-34`、`docs/runbook.md:1-136`、`docs/uncovered_risks.md:1-145`、`docs/decisions/ADR-001-M0-boundary.md` 至 `ADR-011-password-and-oidc-login.md`、`docs/licenses.md:1-20`、`docs/handoff-first.md:1-33`、`docs/handoff-update.md:1-4`。

## 9. 已解决

本节收录已从「已知问题与坑」迁出或本轮新解决项，保留原始报错/现象便于回溯。仍有效的问题见第 6 节。

- [更新: 2026-12-14] **评测看板在 fresh server 上显示空值**（从第 6 节迁入）。原始现象：`GET /api/v1/evaluations` 返回 `value: null`、`observation_count: 0`（`core/governance/evaluation_metrics.py:40-50`）；原因是运行器写入各自 gateway 的 registry（`evaluations/runners/check_m3.py:86-94`），Admin API 读另一份（`core/admin_api/app.py:234-237`）；当时无临时规避，只能在同一进程内先造观测。解决：新增 `core/governance/metrics_store.py:113` 的 `metrics_store_from_env()`，由 `core/context_gateway/server.py:119` 注入 `MetricsRegistry`，观测跨进程持久化；对应第 7 节行动项 1 已完成，133 项 pytest 与 `verify_offline.sh` 全过。
- [更新: 2026-12-14] **审计发现的 6 项运行时缺口**。原始结论（12 能力域审计）：资产目录 `effective_scopes()` 只被测试调用；`mask_payload()` 仅被单测直调、列 mask 是桩；OBO 无生产签发入口；`is_revoked()` 只在 Admin API 生效、MCP 路径未校验；`web/src` 无 `assets`/`data-policies`/`traces/v2` 调用；`infra/Dockerfile.api:1` 仍为 `FROM python:3.12-slim` 且 pip 未用阿里云镜像、`Dockerfile.web` 未复制 `pnpm-workspace.yaml`。解决依次为：`core/context_gateway/permissions.py` 的 `can_read_asset()` + `core/context_gateway/service.py` 的 `fact_filter` + `PATCH /api/v1/assets/{full_name}/scopes`（契约新增 `asset` 决策类型）；`core/governance/payload_mask.py` 包装 payload 读取边界并在 `_execute` 记录 `column/mask` 决策；`POST /api/v1/auth/obo`（scope 只允许收窄、禁止跨租户）；`PermissionGateway.resolve()` 校验撤销清单；`web/src/api/client.ts` 新增三组接口 + `AssetsView.vue` + `PoliciesView.vue` 数据策略标签页 + `TracesView.vue` 切 v2；`infra/Dockerfile.api` 改 `docker.1ms.run/library/python:3.12-slim` 与阿里云 PyPI 镜像、`infra/Dockerfile.web` 复制 `pnpm-workspace.yaml`。新增 8 项 TDD 测试，两个镜像 `docker compose build` 实测通过。
- [更新: 2026-12-14] **Windows 执行 `bash scripts/clone_third_party.sh` 失败**。原始报错：`error: unable to create file ...: Filename too long`、`warning: Clone succeeded, but checkout failed.`、`subprocess.CalledProcessError: Command '['git', '-c', 'http.sslBackend=openssl', 'clone', '--filter=blob:none', 'https://github.com/airbytehq/airbyte.git', 'third_party/airbyte']' returned non-zero exit status 128.`；恢复时还出现 `error: The following untracked working tree files would be overwritten by checkout:` 与 `error: invalid path 'airbyte-integrations/connectors/source-facebook-pages/file::memory:?cache=shared'`。根因：`core.longpaths` 未启用（MAX_PATH=260）；残留仓库 HEAD 为默认分支 `f79c8748`、索引为空，原脚本遇 HEAD 不匹配直接 `SystemExit`；固定 commit `dc9e18d6` 树中含 NTFS 非法字符 `:`/`?` 的路径，`core.longpaths` 与 sparse-checkout 均无法绕过。解决：`scripts/clone_third_party.sh` 所有 git 命令带 `-c core.longpaths=true` 并局部持久化，clone 改 `--no-checkout` 后统一检出固定 commit，残留仓库走 `RESTORE`（`checkout -f`），Windows 下扫描目标树非法路径并临时 `-c core.protectNTFS=false`、容许该单文件创建失败但核对/兜底 HEAD。结果：12 个组件 `7 OK + 5 CLONED`，`airbyte` HEAD 为 `dc9e18d6`、19511 个文件落盘，仅 1 个非法文件名缺失（`git status` 显示 `D`）——这是 Windows 固有限制，不影响 commit 登记与离线校验；若需在 Windows 完整构建该仓库，应改用 WSL/Linux 检出。
- [更新: 2026-12-14] **`verify_offline.sh` 第 3 步 pytest 失败**。原始报错：`FAILED tests/test_audit.py::test_graphiti_factory_builds_client - openai.OpenAIError: Missing credentials. Please pass an 'api_key' ... or set the 'OPENAI_API_KEY' or 'OPENAI_ADMIN_KEY' environment variable.`（`1 failed, 132 passed`）。根因：`Graphiti(uri=...)` 构造时初始化 LLM client 并读取凭据，而该用例只验证工厂装配，却依赖外部环境注入 `OPENAI_API_KEY=sk-dummy`。解决：`tests/test_audit.py:55` 用 `monkeypatch.setenv("OPENAI_API_KEY", "sk-test-only")` 做测试隔离；随后 `bash scripts/verify_offline.sh` 完整输出 `ALL OFFLINE CHECKS PASSED`。
- [更新: 2026-12-15] **阶段 0/1 聚合批次补齐**：(1) 开发态默认运行时不再退回内存：`core/infra/factory.py` 在未显式设置 `data_dir` 时使用 `core/infra/paths.py` 的 `.runtime/data`，事件/payload/轨迹/审计/资产目录/数据源/解析血缘统一文件持久化；`core/admin_api/app.py` 与 `core/context_gateway/permissions.py` 的目录路径统一走 `default_data_dir()`。(2) 删除 `PolicyStore.DEFAULT_POLICIES` 硬编码，新增版本化 `config/policies.yaml`，文件缺失 fail-closed。(3) Admin `/api/v1/sources` 从内存数组改为 `core/catalog/source_store.py` 的 `SourceStore` 持久化（原子写入、tenant 隔离、校验 type/health）。(4) `PermissionGateway.can_read_asset` 改为未登记资产默认拒绝，`bootstrap_gateway` 按夹具 tenant 登记语义映射资产；`DataPolicy` 增加 `deny_tags`/`require_tags` 资产标签 ABAC 并在 `can_read_asset` 强制校验。(5) `SemanticResolver` 的 `_index` 内存字典替换为 `core/semantic_layer/lineage_store.py` 的 SQLite `ResolvedFactStore`，重启后 `get_fact`/`explain_provenance` 仍能还原映射血缘。(6) `AgentTraceV2` + 契约 schema 增加 `plan`/`result`/`root_cause`，网关记录意图/结果摘要/拒绝根因，前端 `TracesView` 展示。(7) `FileEventStore` 补 OTel `storage.event_store.search`/`get_by_ids` span；视频/CUA 夹具改用确定性 ULID，评测执行器通过 `evaluations/runners/_isolation.py` 使用独立临时数据目录，重复运行幂等。验证：`.venv/Scripts/python.exe -m pytest -q` → `141 passed, 2 warnings`；M0–M3 执行器全部 `[PASS]`；`pnpm --dir web build` 通过；新增 `tests/test_phase0_phase1_governance.py` 8 项测试，并按新契约更新 `test_runtime_config.py`/`test_data_policy.py`。该批次已提交推送 `e0ab5af`。
- [更新: 2026-12-15] **Phase 1 剩余项补齐**：(1) 目录 v2：`AssetCatalog` 增加 `list_scopes`/`set_mirror`，`AssetRecord` 增加 `mirror_status`/`mirrored_at`；Admin 新增 `GET /api/v1/asset-namespaces/scopes`、`PUT /api/v1/asset-namespaces/scopes/{namespace}`（命名空间 ACL）与 `POST /api/v1/assets/{full_name}/sync`（external 免 ETL 镜像同步：校验 source_ref 在数据源注册表存在且非 down，持久化 `mirrored`/`failed`）；前端的 `AssetsView.vue` 增加“命名空间 ACL”对话框、镜像状态列与“同步镜像”操作。(2) 列级血缘前端：`SemanticsView.vue` 血缘抽屉增加“资产 / 列血缘”列展示 `asset_ref` 与 `asset_ref.source_field`。(3) 运行时策略：新增版本化默认文件 `config/data_policies.yaml`（含 `ops:read` deny_tags `pii` 与 `sales:read` mask `customer_email`），`DataPolicyStore.load()` 缺失时 fail-closed；`PoliciesView.vue` 将数据策略裸 JSON 文本域改为结构化编辑器（scope / 行规则 / 列规则 / deny_tags / require_tags），并新增“OBO 签发”标签页调用 `POST /api/v1/auth/obo`。(4) Tracing v2：`TraceFeedbackLoop.record_v2` 记忆文本纳入 plan/result/root_cause；新增数据集驱动评测 `evaluations/datasets/phase1_cases.json` + `evaluations/runners/check_phase1.py`（11 项检查覆盖目录 ACL、未登记拒绝、标签 ABAC、列血缘分重启还原、Tracing v2 诊断与 v2 回流影响召回），已纳入 `scripts/verify_offline.sh` 第 4 步。验证：全量 pytest `145 passed, 2 warnings`（新增 `tests/test_phase1_remaining.py` 4 项）；`check_phase1.py` 11 项全 `[PASS]`；`pnpm --dir web build` 通过；M0–M3 复跑全 `[PASS]`。阶段 2–7 仍未实现（详见第 2 节未完成项 7：本体与语义编译、真实向量检索、质量引擎、声明式管线/DAG、多 Agent 与四层记忆、BI 问数、完整 compose 与浏览器 E2E）。
