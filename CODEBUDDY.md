# CODEBUDDY.md

This file provides guidance to CodeBuddy Code when working with code in this repository.

## 项目概览

`build-data-4-agent` 是领域数据工程化平台：把时序数据、视频流、Computer use 轨迹、业务系统与 API 数据统一转换为"可信上下文"，通过 MCP Context Gateway 供 AI Agent 消费。产品目标与硬约束见 `领域数据工程化平台.md`，M0–M3、P0–P5、双登录已完成；开发/离线评测链路可跑通，生产形态仍有阻塞项（见下方"权威状态"）。

技术栈：Python `>=3.11,<3.13`（`uv` 管理，`pyproject.toml` + `uv.lock`）+ Vue 3 / TypeScript / Vite（`web/`，`pnpm` + 离线缓存）。

## 常用命令

### 依赖安装
```bash
uv sync
cd web && pnpm install --offline
```

### 测试
```bash
.venv/Scripts/python.exe -m pytest -q                              # 全部（约 91 项）
.venv/Scripts/python.exe -m pytest -q tests/test_gateway.py        # 单个测试文件
.venv/Scripts/python.exe -m pytest -q tests/test_gateway.py::test_xxx  # 单个用例
.venv/Scripts/python.exe -m pytest -q -k keyword                   # 按关键字筛选
```
`pytest` 配置在 `pyproject.toml` 的 `[tool.pytest.ini_options]`：`asyncio_mode = "auto"`、`testpaths = ["tests", "evaluations"]`、`pythonpath = ["."]`。仓库未配置独立的 Python lint 工具；前端类型检查随 `vue-tsc --noEmit` 在构建时执行。

Windows 上切勿用系统 Python 跑 pytest：`fastapi 0.110` / `starlette 0.36.3` / `httpx 0.28.1` 组合会报 `TypeError: Client.__init__() got an unexpected keyword argument 'app'`。始终用 `.venv/Scripts/python.exe` 或 `uv run`。

里程碑评测（可独立于 pytest 运行）：
```bash
uv run python evaluations/runners/check_m0.py
uv run python evaluations/runners/check_m1.py
uv run python evaluations/runners/check_m2.py
uv run python evaluations/runners/check_m3.py
```

### 前端
```bash
pnpm --dir web install --offline && pnpm --dir web build   # vue-tsc --noEmit && vite build
cd web && pnpm dev               # 开发服务器
```

### 启动服务
```bash
uv run uvicorn core.admin_api.app:app --port 8000                          # Admin API /api/v1
uv run python -m core.context_gateway --transport stdio                    # MCP stdio（令牌来自环境）
uv run python -m core.context_gateway --transport sse --host 127.0.0.1 --port 8765
```
Gateway CLI 参数见 `core/context_gateway/__main__.py`（`--bootstrap-fixtures` 仅用于本地开发注入夹具）。

### 离线校验与全栈
```bash
bash scripts/verify_offline.sh   # MANIFEST commit 校验 + 禁公网扫描 + pytest + M0–M3 评测 + 前端构建
bash scripts/clone_third_party.sh
bash scripts/build_third_party.sh
bash scripts/dev_up.sh           # 本地镜像 build + up --pull never
```
`verify_offline.sh` 默认用 `.venv/Scripts/python.exe`，该路径不存在时回退 `python3`；末行 `ALL OFFLINE CHECKS PASSED` 才算全过。全脚本启动：`docker compose --project-directory infra build && docker compose --project-directory infra up --pull never -d`。

## 架构（大局）

数据流：
```
L1 分散接入 → 事件归一 → 统一上下文层（语义 / 压缩 / 时间 / 权限）
            → MCP Context Gateway → AI Agent
                    ↓
          Admin API → Vue 前端（只读管理页）
```

不可违反的核心边界：
- Agent 只与 `core/context_gateway` 暴露的 MCP 工具交互，禁止通用执行能力。`contracts/mcp_tools.yaml` 是唯一白名单：7 个工具（`list_capabilities`、`search_context`、`get_fact`、`query_timeseries`、`describe_video`、`replay_trajectory`、`explain_provenance`），永久禁止 `execute_sql` / `run_shell` / `http_request` / `register_tool`；身份令牌只能由可信传输层注入，不得出现在 Agent 可见的工具参数中。
- 连接器走本地 `third_party/` clone + 固定 commit，不自研；自建只做语义层、压缩层、权限网关与治理闭环。
- `event_time`（事实发生）与 `ingest_time`（系统获知）分离，检索默认按前者；每条 fact 必须带 `provenance` 与 `valid_from/valid_to`，否则不允许返回。
- 外部返回文本统一标记为不可信；越权必须拒绝并写审计，不允许降级返回部分数据。

模块职责（详见 `docs/architecture.md`）：

| 目录 | 职责 |
|---|---|
| `contracts/` | 冻结的 JSON Schema 与 MCP 工具白名单 |
| `semantics/` | 声明式实体、指标、字段映射、轨迹过滤策略 |
| `core/adapter_sdk/` | 统一适配器协议、健康注册、重试/降级 |
| `core/normalization/` | 事件归一、契约校验、事件存储 |
| `core/semantic_layer/` | 指标解析、受控聚合、字段血缘 |
| `core/compression/` | 时序 / 视频 / CUA 压缩器（async `Compressor` 协议） |
| `core/temporal_memory/` | bi-temporal 协议、Graphiti 与内存后端 |
| `core/context_gateway/` | FastMCP server、权限网关、传输层身份注入 |
| `core/governance/` | 注入防护、轨迹回流、评测指标、策略存储 |
| `core/admin_api/` | FastAPI `/api/v1`，与 MCP 共享权限网关和语义层 |
| `core/infra/` | 运行时工厂、生产配置校验、启动制品校验 |
| `adapters/` | 五个源适配器（业务 / 视频 / CUA 为离线夹具） |
| `web/` | Vue 3 管理前端五页 + 登录/回调 + 路由守卫 |
| `scripts/` | clone / build / verify_offline / dev_up |
| `infra/` | docker-compose + 本地 Dockerfile + OTel 配置 |
| `evaluations/` | M0–M3 评测集与执行器 |

需要跨多个文件才能理清的关键机制：
- **契约冻结**：`contracts/` 四个 JSON Schema + 工具白名单；变更需升版本并同步评测。
- **语义口径版本化**：`semantics/metrics.yaml` 规定口径变更必须升 `metric_urn` 版本号，禁止原地覆盖；`core/semantic_layer/repository.py` 拒绝修改口径字段，写回 YAML 用临时文件 + `os.replace`。
- **生产 fail-closed**：`core/infra/config.py` 要求显式配置审计库、Kafka、MinIO、Qdrant、Graphiti、OTLP、OIDC；`core/infra/artifacts.py` 校验 `third_party/MANIFEST.yaml` 的组件状态，缺配置/SDK/产物直接拒绝启动，不退回内存夹具。
- **身份与认证**：`core/identity.py` 支持用户名密码（PBKDF2 本地用户库 + 1 小时 JWT）与 OIDC/JWKS，两者都产出 Bearer token 并共用 RBAC；`X-Auth-Token` 仅本地兼容，生产必须用 Bearer。
- **存储**：开发/评测默认内存实现（事件、payload、trace），进程重启丢失；生产需替换为 Kafka + 对象存储 + Qdrant。

## 权威状态与仓库约定

- 当前权威风险状态是 `docs/uncovered_risks.md`（`README.md` 的"已知限制"章节已过时）；完整交接结论见 `handoff.md`，逐项架构决策见 `docs/decisions/ADR-*.md`，运维与环境变量见 `docs/runbook.md`。
- **不要改动**：`third_party/` clone 源码（补丁放 `third_party/patches/`）、`contracts/` 冻结契约、`semantics/metrics.yaml` 的口径原地覆盖、`.codebuddy/`（项目数据目录，非临时缓存）。
- Windows 上从仓库根用 Glob/Grep 会被 `vendor/npm/.pnpm-store` 的断链目录打断（`@...aix-ppc64: 系统找不到指定的路径`）；把搜索限定到 `docs/`、`core/`、`web/src/` 等具体目录。
- Admin API 的写接口（`PUT /api/v1/metrics`、`PATCH /api/v1/policies`）会真实写回仓库 YAML；测试必须隔离路径，避免污染 `semantics/*.yaml` 与 `config/policies.yaml`（后者首次 PATCH 才创建）。
- 评测看板在 fresh server 上显示空值：运行器写入各自 gateway 的 `MetricsRegistry`，Admin API 读另一份，`GET /api/v1/evaluations` 五项 `value` 为 `null`（跨进程汇聚尚未实现）。
- `pytest` 有一条既有的 Pydantic 弃用 warning（`third_party/graphiti/graphiti_core/driver/search_interface/search_interface.py:22`），忽略即可，勿改 clone 源码。
- 生产配置、本地用户库、静态令牌等机密只通过环境变量注入，变量清单见 `docs/runbook.md` 与 `core/infra/config.py`；`config/users.json` 仅供开发/评测。
