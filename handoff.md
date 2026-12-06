# 项目交接：build-data-4-agent

生成日期：2026-12-06。依据 `docs/handoff-first.md:1-33` 编写；所有结论尽量给出 `文件路径:行号` 或 commit hash，无法从仓库验证的内容明确标注“待确认”。

## 1. 一句话现状

**部分可运行**：开发/离线评测链路已完整跑通（`bash scripts/verify_offline.sh` 输出 `ALL OFFLINE CHECKS PASSED`，末行见 `scripts/verify_offline.sh:57`），生产形态仍不能宣称完成；卡点是评测指标未跨进程汇聚、组件二进制/工具链、干净机断网重建、Docker 本地镜像、浏览器 E2E 与外部许可核实（`docs/uncovered_risks.md:137-142`）。

## 2. 目标与进度

**本轮目标**：按 `docs/handoff-first.md:1-4` 产出可交接的现状说明；项目总目标见 `README.md:3-4`（把多源数据统一为可信上下文，经 MCP Context Gateway 供 Agent 消费），硬性约束见 `领域数据工程化平台.md:7-13`。

**已完成**

- M0–M3 主体功能已落地：契约冻结、事件归一、MCP 网关、语义层、压缩器、Admin API、评测看板等（`README.md:8-43`）。
- P0–P5 的 13 项纯代码风险已关闭：生产 OIDC fail-closed、身份来源、SSE 中间件、错误刷新/降级、OTLP、Graphiti 工厂、登录审计与锁定、前端时间轴与数据源管理、按需加载、注入防护与配置热重载（`docs/uncovered_risks.md:112-128`）。
- 语义层与策略编辑闭环已落地：`SemanticsView.vue` 可编辑展示字段并查看血缘，`PoliciesView.vue` 可增删改策略；`PUT /api/v1/metrics` 与 `PATCH /api/v1/policies` 真实写回 YAML（`docs/uncovered_risks.md:130-135`；`core/admin_api/app.py:162-176`、`core/admin_api/app.py:200-212`）。
- 本次执行 `bash scripts/verify_offline.sh` 通过：12 项 MANIFEST commit 校验、禁公网扫描、91 项 pytest、M0–M3 评测、前端离线构建全部通过（`scripts/verify_offline.sh:10-57`）。

**未完成（按优先级排序）**

1. 评测指标跨进程未汇聚：运行器把观测写入各自 gateway 的 `MetricsRegistry`，Admin API 使用另一份 registry，fresh server 的 `GET /api/v1/evaluations` 五项 `value` 为 `null`、`observation_count` 为 0（`core/governance/evaluation_metrics.py:36-50`；`core/context_gateway/server.py:116`；`evaluations/runners/check_m3.py:86-94`；`core/admin_api/app.py:234-237`）。
2. 组件二进制/工具链阻塞：MANIFEST 中 VideoPipe / mcp-toolbox / airbyte / kafka / minio / qdrant / opentelemetry-collector 状态仍为 `cloned`，生产启动制品校验只允许 `installed_editable` / `built` / `checked_out`（`third_party/MANIFEST.yaml:52-128`；`core/infra/artifacts.py:26-49`；`docs/uncovered_risks.md:138`）。
3. 干净机离线重建未验证：`vendor/wheels` 缺 `opencv-python-headless` wheel（`docs/uncovered_risks.md:139`）。
4. Docker 基础镜像仍为远程镜像；真实 OTel Collector→后端链路与 Graphiti 服务未联调（`docs/uncovered_risks.md:140`；`infra/docker-compose.yml:20-27`）。
5. 浏览器端 E2E 未做；`README.md:89-101` 的“已知限制”部分已被 `docs/uncovered_risks.md:112-135` 取代，存在阅读歧义。
6. PRD §12 R1–R6 外部许可/协议核实未完成（`领域数据工程化平台.md:675-688`；`docs/licenses.md:1-20`）。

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
| `core/context_gateway/server.py:83-119` | gateway 装配、生产/开发运行时分支 | `server.py:116` 每次装配新建 `MetricsRegistry`，评测数据不跨进程 |
| `core/context_gateway/transport.py:31-86` | stdio/SSE 身份注入 | SSE 真实跨进程会话与恢复未验证（`docs/decisions/ADR-008-P3-mcp-transport.md:20-24`） |
| `core/admin_api/app.py:63-242` | 16 个 `/api/v1` 端点、模块级 `app` | `app.py:242` 导入即创建 app；写接口必须隔离测试路径，避免污染仓库 YAML |
| `core/governance/policy_store.py:25-70` | 策略默认与原子写回 | 文件不存在时返回内存默认；首次 PATCH 才落盘（`policy_store.py:31-35`） |
| `core/governance/evaluation_metrics.py:27-50` | 五项评测指标汇总 | 纯内存 registry，fresh server 指标为 `null`（第 2 节未完成项 1） |
| `core/identity.py:117-127,175-178,228-238,330-335` | 本地 JWT、用户库、OIDC、身份选择 | 生产密钥/用户库缺失即失败；只改变量名相关逻辑，不写真实值 |
| `core/infra/config.py:20-94`、`core/infra/artifacts.py:16-49` | 生产配置校验与启动制品校验 | 缺配置/SDK/MANIFEST 状态非白名单直接拒绝启动 |
| `web/src/api/client.ts:50-150` | 统一 API 层与 Bearer 注入 | 错误详情来自后端 `detail`；新增接口必须带 authHeaders |
| `web/src/views/*.vue`、`web/src/router/index.ts:4-29` | 五个管理页 + 登录/回调 + 路由守卫 | 页面必须完整交互，不接受 demo/占位；登录态来自 `sessionStorage`（`web/src/auth.ts:37-43`） |
| `scripts/verify_offline.sh:10-57`、`scripts/dev_up.sh:7-12` | 离线校验与本地全栈启动 | `verify_offline.sh:51-55` 在无 node 时走 `cmd.exe` 回退；`dev_up.sh` 本次未执行 |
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

**未验证**

- 全新环境的 `uv sync` / `pnpm install --offline`；`bash scripts/build_third_party.sh`；`bash scripts/dev_up.sh`。
- 浏览器 E2E、真实 MCP 客户端跨进程握手/会话恢复、生产环境变量 + 真实 Kafka/MinIO/Qdrant/Graphiti/OTel Collector 启动、断网命名空间全量重建（`docs/uncovered_risks.md:137-142`）。

## 6. 已知问题与坑

- **根目录 Glob/Grep 会被断链目录打断**：报错原文 `rg: .\vendor\npm\.pnpm-store\...\@esbuild\aix-ppc64: IO error ... 系统找不到指定的路径。(os error 3)`，同类还涉及 `rollup`、`fsevents` 与 `web/node_modules`。触发条件：从仓库根用 Glob/Grep 扫描全部目录。临时规避：把搜索限定到 `docs/`、`core/`、`web/src/`，列目录用 `ls`。根因推测：pnpm 离线缓存保留跨平台可选依赖目录，Windows 上部分路径不存在；本次会话观察，仓库无日志文件。
- **`unplugin-vue-components` 离线安装失败**：报错原文（来自上次会话上下文，仓库无日志，复现待确认）`ERR_PNPM_UNEXPECTED_STORE`；加 `--store-dir ../vendor/npm/.pnpm-store` 后为 `ERR_PNPM_NO_OFFLINE_META Failed to resolve unplugin-vue-components@latest`。规避方式：零依赖手动注册 Element Plus（`web/src/element-plus.ts:1-70`；`docs/uncovered_risks.md:126,141`）。根因推测：离线缓存缺该包元数据；联网安装需用户重新授权。
- **系统 Python 跑 pytest 报 `TypeError: Client.__init__() got an unexpected keyword argument 'app'`**（来自上次会话上下文，仓库无日志，复现待确认）。触发条件：系统 `fastapi 0.110` / `starlette 0.36.3` / `httpx 0.28.1` 组合。规避方式：始终用 `.venv/Scripts/python.exe -m pytest -q`。
- **pytest 有 1 条既有 warning**：`PydanticDeprecatedSince20: Support for class-based config is deprecated`，位置 `third_party/graphiti/graphiti_core/driver/search_interface/search_interface.py:22`。规避方式：忽略；不得直接修改 clone 源码，补丁需放 `third_party/patches/`（`docs/runbook.md:37-39`）。
- **生产缺配置/SDK 会直接失败**：报错原文 `生产环境缺少必需配置: ...`、`生产环境缺少本地组件 SDK: ...`（`core/infra/config.py:79-94`），以及 `生产启动制品校验失败: ...`（`core/infra/artifacts.py:46-49`）。触发条件：`PLATFORM_ENV=production` 且配置或 MANIFEST 状态不合规。规避方式：补齐配置/本地 SDK/构建产物，不要退回内存夹具。
- **开发静态令牌不可用于生产**：`X-Auth-Token` 仅为本地兼容入口（`docs/runbook.md:107`）；生产必须 Bearer（`core/context_gateway/transport.py:41-47`）。
- **评测看板在 fresh server 上显示空值**：`GET /api/v1/evaluations` 返回 `value: null`、`observation_count: 0`（`core/governance/evaluation_metrics.py:40-50`）。原因是运行器写入各自 gateway 的 registry（`evaluations/runners/check_m3.py:86-94`），Admin API 读另一份（`core/admin_api/app.py:234-237`）；当前无临时规避，只能在同一进程内先造观测。

## 7. 下一步行动

1. **打通评测观测到 Admin API**：改 `core/governance/evaluation_metrics.py:27-50` 与 `core/context_gateway/server.py:116`，让 `core/admin_api/app.py:234-237` 读到持久化观测。可选项：A. 观测写入审计/独立表（推荐，跨进程可靠）；B. 启动时从评测结果文件导入（简单但依赖文件位置）。验收标准：新起 Admin API 后用 admin Bearer 调 `/api/v1/evaluations`，五项 `value` 均为 `[0,1]` 内数字且 `observation_count >= 5`，并补 pytest 覆盖。
2. **补齐干净机离线依赖**：处理 `vendor/wheels` 缺 `opencv-python-headless` wheel（`docs/uncovered_risks.md:139`）。验收标准：在断网/新 venv 中完成依赖安装，并执行 `bash scripts/verify_offline.sh` 输出 `ALL OFFLINE CHECKS PASSED`。
3. **产出本地组件制品并解除生产校验阻塞**：按 `third_party/MANIFEST.yaml:52-128` 的 `build` 命令执行 `scripts/build_third_party.sh:19-27`，把相关状态推进到 `built` / `installed_editable` / `checked_out`。验收标准：`core/infra/artifacts.py:16-49` 在 `PLATFORM_ENV=production` 下不再抛 `ComponentUnavailableError`，且 `bash scripts/dev_up.sh:7-12` 以 `--pull never` 启动成功。
4. **补浏览器 E2E**：以 `web/src/router/index.ts:4-29` 的路由与 `web/src/auth.ts:45-80` 的登录为入口，覆盖五页、数据源 CRUD、指标编辑、策略保存。可选项：A. 用本地 OIDC stub + 密码登录做真实浏览器测试（推荐）；B. 只跑组件级测试（不足以验收）。验收标准：真实浏览器无 console error，关键写操作后刷新页面数据保持。
5. **关闭 R1–R6 外部核实**：逐项记录 `领域数据工程化平台.md:675-688` 与 `docs/licenses.md:1-20` 的结论。验收标准：每项有书面结论与许可证文件链接，未通过的项保持阻塞标记。

## 8. 接手须知

- **不能碰**：`third_party/` clone 源码（`docs/runbook.md:37-39`、`领域数据工程化平台.md:313`）；`contracts/` 冻结契约（`README.md:12-13`）；`semantics/metrics.yaml:2-4` 的口径原地覆盖；`.codebuddy/` 项目数据目录（用户全局约定，非仓库文件）。
- **密钥与环境变量（只列变量名，不列值）**：身份/认证见 `core/identity.py:117-127,175-178,228-238,330-335`、`core/auth_context.py:34`、`core/context_gateway/transport.py:60`：`PLATFORM_ENV`、`PLATFORM_OIDC_ISSUER`、`PLATFORM_OIDC_AUDIENCE`、`PLATFORM_OIDC_JWKS_URL`、`PLATFORM_OIDC_ALGORITHMS`、`PLATFORM_OIDC_SCOPE_CLAIM`、`PLATFORM_OIDC_TENANT_CLAIM`、`PLATFORM_OIDC_CLIENT_SECRET`、`PLATFORM_USER_STORE`、`PLATFORM_PASSWORD_JWT_SECRET`、`PLATFORM_LOCAL_TOKEN_ISSUER`、`PLATFORM_LOCAL_TOKEN_AUDIENCE`、`PLATFORM_LOCAL_TOKEN_TTL`、`PLATFORM_MCP_AUTH_TOKEN`。
- **基础设施环境变量**：`core/infra/config.py:39-53`：`PLATFORM_AUDIT_DATABASE_URL`、`PLATFORM_KAFKA_BOOTSTRAP`、`PLATFORM_KAFKA_TOPIC`、`PLATFORM_MINIO_ENDPOINT`、`PLATFORM_MINIO_ACCESS_KEY`、`PLATFORM_MINIO_SECRET_KEY`、`PLATFORM_MINIO_SECURE`、`PLATFORM_QDRANT_URL`、`PLATFORM_GRAPHITI_URL`、`OTEL_EXPORTER_OTLP_ENDPOINT`。
- **前端环境变量**：`web/src/auth.ts:5-10`：`VITE_OIDC_AUTHORITY`、`VITE_OIDC_CLIENT_ID`、`VITE_OIDC_AUDIENCE`、`VITE_OIDC_SCOPE`、`VITE_OIDC_REDIRECT_URI`、`VITE_OIDC_AUTHORIZE_URL`；另见 `docs/runbook.md:99-105`。
- **本地用户库**：`config/users.json` 仅开发/评测使用，生产必须挂载外部用户库（`docs/runbook.md:78`；`docs/decisions/ADR-011-password-and-oidc-login.md:25`）。不要在本文件写入任何 token、密码或密钥值。
- **外部依赖位置**：`third_party/MANIFEST.yaml:8-128`（本地 clone 与固定 commit）、`vendor/wheels`、`vendor/npm/.pnpm-store`（离线缓存）、`docs/licenses.md:1-20`（许可证汇总）。
- **Git 基线**：当前分支 `main`，HEAD 与 `origin/main` 同为 `2a5ca94 Initial commit`；`git diff main...HEAD` 为空。工作区只有 `README.md` 被修改（`+100/-1`），其余 `adapters/`、`core/`、`docs/`、`web/` 等目录及根目录 `handoff.md` 均未跟踪。提交前先确认是否要把这些目录纳入版本控制。
- **相关文档**：`README.md:1-101`、`领域数据工程化平台.md:1-720`、`docs/architecture.md:1-34`、`docs/runbook.md:1-136`、`docs/uncovered_risks.md:1-145`、`docs/decisions/ADR-001-M0-boundary.md` 至 `ADR-011-password-and-oidc-login.md`、`docs/licenses.md:1-20`、`docs/handoff-first.md:1-33`、`docs/handoff-update.md:1-4`。
