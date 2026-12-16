---
name: 领域数据工程化平台 M0/M1/M2/M3/P0-P5 未覆盖风险与 PRD 漂移
description: M0/M1/M2/M3 与 P0-P5 生产化交付后所有未覆盖风险，以及 PRD 新增章节造成的既有实现违规
type: project
---

截至 2026-12-03，M0（18 测试）与 M1（30 测试）已实现且验收通过，但以下风险未覆盖。

**运行时与生产化**
- 事件存储与 payload 存储为内存实现，重启丢失；生产需 Kafka + S3 兼容对象存储。
- 身份为静态 token 映射（opaque token → scope），生产需替换为可信 IdP。
- 语义检索为关键词别名匹配，未接向量检索；别名未覆盖的提问回退到系统事件指标。
- 注入防护仅有 `trust_boundary: untrusted_external_data` 标记，未做指令性文本检测（PRD M3 范围）。
- 只验证进程内 `FastMCP.call_tool()`，未测 stdio / SSE 跨进程传输与会话。
- Graphiti 适配器未与真实 Neo4j/FalkorDB + LLM 联调，只验证官方 API 用法与 fail-closed 路径。
- 时序压缩器异常召回依赖 z-score 阈值 3.0，缺客观质量指标（PRD R7），需评测集持续迭代。

**PRD 新增章节导致的既有实现违规（2026-12-03 发现）**
- §5.3 要求所有开源集成组件以 `third_party/` 本地 clone + 固定 commit 安装，禁止 `pip install <公网包名>` 与 `docker pull`。M0 的 `mcp`（FastMCP）来自公网 pip，M1 的 `graphiti-core` 设为可选 pip extra，两者均违规，需改为本地 editable 安装。
- `third_party/MANIFEST.yaml`、`third_party/patches/`、启动制品校验均未建立；§5.3 第 3 条要求不匹配时拒绝启动而非静默回退。
- §5.1 新增的 `AdapterError` 枚举（Retryable/Fatal/AuthExpired）、SDK 层重试策略、OTel 装饰器、asyncio 并发调度均未实现。
- §5.3 第 5 条：组件崩溃需返回 `Retryable` 并降级返回已有 fact 且标注 `degraded: true`，未实现。
- §4.4 Admin API（FastAPI `/api/v1`，9 个端点，与 MCP Gateway 共享权限网关和语义层）未实现；是否属于 M3 待确认。
- §7.4 统一 `Compressor` Protocol 要求 `async compress(events, intent, token_budget) -> CompressedSegment`；M1 的 `TimeseriesCompressor` 是同步方法且入参为 `list[Point]`，签名不符，需补适配层。
- §7.1 要求 NumPy + pandas 来自本地 `vendor/` 离线缓存；M1 用标准库 `statistics` 实现，无 `vendor/` 目录。

**外部核实未完成**
- PRD §12 R1–R6：Airbyte/连接器 LICENSE、SenseVoice 权重许可、OpenCUA 仓库路径、AReaL ATDP 协议、SFT 下降数字、MCP 权限标准，投产前必须逐一核实。

**M2 完成后的新增/剩余风险（2026-12-04）**
- vus 虽已本地 editable 安装（`--no-deps`），但缺 cv2/numpy 运行依赖，`import vus` 失败；视频主路径仍是离线夹具，`use_local_vus=True` 会 fail-closed。
- OpenCUA 主仓 clone 成功且本地 schema 可导入，但 `tool/`（AgentNetTool）submodule 因网络 EOF 只部分检出；M2 只用主仓 DataProcessor。
- VideoPipe 仅登记 MANIFEST，未 clone、未编译；RTSP 直播快/慢双系统未实现。
- M2 视频/CUA 仍走离线夹具，真实 vus / OpenCUA 管线只验证导入与 schema，未做端到端媒体处理。
- 视频 token 预算 20000 下 30 帧约 9592 tokens；预算收紧会抽稀代表帧，需在真实数据上调阈值。
- §5.1 的 AdapterError 枚举、OTel 装饰器、asyncio 并发调度仍未实现；§5.3 启动制品校验、§4.4 Admin API 仍未实现。
- FastMCP 与 Graphiti 的 §5.3 公网 pip 违规在 M2 中未整改（已登记 MANIFEST 为 NONCOMPLIANT）。

**PRD 再次扩展（2026-12-04，M3 规划时发现）**
- §12 M0/M1/M2 DoD 被追加：`clone_third_party.sh` / `build_third_party.sh` / `verify_offline.sh`、前端数据源管理页、Admin API OpenAPI、配置热重载、VideoPipe 本地编译与 Python 调用、前端时间轴交互、组件宕机 `degraded: true` 降级——这些在 M0/M1/M2 验收时均不存在。
- §12 M3 DoD 要求：前端评测看板展示五项指标、OTel 覆盖 MCP→语义层→存储全链路、全栈完全断网持续运行。
- §10 新增 Vue 3 + TypeScript 前端五页职责、Admin API FastAPI `/api/v1`、`src/` 与 `web/` 仓库结构、`vendor/` 离线 wheel/npm 缓存；当前实现用 `core/` 且无 `web/`、`scripts/`、`infra/`、Admin API。
- §11 要求 MANIFEST 用 `projects:` 结构含 license/build/health，四个脚本幂等且断网可跑，CI 检查 HEAD/commit、禁公网安装、LICENSE 汇总；当前 MANIFEST 是 `components:` 结构且无脚本。

**M3 完成后的新增/剩余风险（2026-12-04）**
- 上述 §10/§11 的仓库结构、Admin API、MANIFEST `projects:`、四个脚本与前端五页已在 M3 落地；M3 DoD 与离线脚本本地验证通过。
- 事件、payload、trace 存储仍是进程内实现，重启丢失；Admin API 仍使用静态 token 映射，未接可信 IdP。
- 注入防护仍是正则规则匹配加降权前缀；红队 8 例通过不代表能抵御语义改写、多语言混合、编码绕过或模型化攻击。
- OTel 验证使用 InMemorySpanExporter；OTel Collector 配置存在，但未验证真实 collector 到后端的导出链路。
- 轨迹回流只验证本地 TraceStore 对事实召回排序的影响；未接生产特征库、在线评价/漂移检测或人工反馈闭环。
- 前端 build 通过但有大 chunk warning（超过 500 kB），未做代码分割，也未做浏览器端 E2E 与完全离线运行验证。
- `verify_offline.sh` 在当前已安装依赖环境通过；未用全新干净机器、断网命名空间或 `vendor/` 缓存实际重建验证。
- §5.1 的 `AdapterError` 枚举、SDK 层重试、`asyncio` 并发调度仍未实现；`degraded` 仅见于状态枚举和压缩结果元数据，不构成组件崩溃时返回已有 fact 的降级链路。
- FastMCP 与 Graphiti 的 §5.3 公网 pip 违规仍未整改；MANIFEST 继续标记 `NONCOMPLIANT`，启动制品校验尚未形成闭环。
- VideoPipe、Kafka、MinIO、Qdrant、OTel Collector 仅登记或配置，未本地构建并端到端启动验证；真实 Graphiti 服务仍未联调。
- §12 R1–R6 外部许可与协议核实仍未完成，投产前必须逐项闭环。

**P0 完成后的新增/剩余风险（2026-12-04）**
- MCP 工具契约与签名已移除 `auth_token`，生产模式拒绝显式令牌；`ContextVar` 传输层注入、OIDC/JWKS、Admin Bearer、前端 OIDC PKCE 登录均已落地并通过测试。
- 真实 stdio/SSE 传输尚未实现；当前身份注入只由进程内测试与 Admin API 请求证明，P3 必须补齐跨进程会话绑定。
- 静态令牌仅保留在非生产环境；生产必须配置 `PLATFORM_OIDC_ISSUER` / `PLATFORM_OIDC_AUDIENCE`，否则启动 fail-closed。
- 前端 OIDC 环境变量未配置时登录页会报错；部署时必须注入 IdP 配置并做真实浏览器 E2E。
- FastMCP 仍来自公网 pip，Graphiti 仍为可选公网 extra；§5.3 合规缺口未在 P0 关闭。

**P1 完成后的新增/剩余风险（2026-12-04）**
- 运行时工厂、生产配置校验、Kafka/Qdrant/MinIO 适配器骨架与持久化 TraceStore 已落地；生产缺配置或 SDK 时 fail-closed，不再静默退回内存。
- Kafka/MinIO/Qdrant/Graphiti 的 SDK 与本地构建产物当前均不可用，生产适配器只完成代码与配置闭环，未做真实组件端到端联调。
- 轨迹持久化目前以 SQLAlchemy URL 验证，生产仍需按部署环境配置非内存数据库并做备份/恢复演练。
- Graphiti 生产客户端工厂仍未实现；`GraphitiTemporalMemory` 仍依赖外部注入 client 与本地 registry 守卫。
- OTel Collector 真实导出链路仍未验证，P5 必须补齐本地构建、resource 属性与 collector→后端验证。

**P2 完成后的新增/剩余风险（2026-12-04）**
- `AdapterError` 三分类、retry/backoff、OTel adapter span、并发 ingest、真实健康注册表与 `degraded` 返回已落地并通过测试。
- 降级目前由测试模拟上游故障；生产健康探针需接 Kafka/VideoPipe/Airbyte 实际心跳与超时策略。
- `degraded_sources` 当前列出所有非健康来源，未按 query 命中事件做源级裁剪；大规模部署时需按租户与结果集过滤。
- `AuthExpiredAdapterError` 只定义未触发刷新流程；真实 IdP token 刷新与重认证仍待 P3 传输层联调。

**P3 完成后的新增/剩余风险（2026-12-04）**
- `python -m core.context_gateway --transport stdio|sse` 已落地；stdio 由环境令牌注入，SSE 由 Bearer 中间件按请求注入并通过测试。
- FastMCP 仍来自公网 pip，MANIFEST 仍标记 `NONCOMPLIANT`；本地 clone + 固定 commit 留待 P5。
- SSE/stdio 只完成 ASGI/上下文单元测试，未用真实 MCP 客户端完成跨进程握手与会话恢复。
- `--bootstrap-fixtures` 仅为本地开发入口，生产必须依赖持久化存储；部署文档需强化该约束。

**P4 阻塞报告（2026-12-04）**
- P4 未标记完成：本地缺 `third_party/fastmcp`、`graphiti`、`VideoPipe`、`kafka`、`minio`、`qdrant`、`opentelemetry-collector`。
- `cv2`、`numpy`、`graphiti_core` 未安装；vus 真实管线和 Graphiti 真实客户端无法启动。
- OpenCUA `AgentNetTool` submodule 仍为 partial checkout，CUA 只保留 schema 校验与离线夹具。
- VideoPipe 为 C++17 组件，当前 Windows 环境无构建产物；Kafka/MinIO/Qdrant/OTel Collector 也无可构建本地源码。
- 解除阻塞需要用户允许首次联网 clone 或预置本地 clone/vendor 缓存，并提供 C++/Go/Rust 工具链与非 Windows 构建环境。

**P5 完成后的新增/剩余风险（2026-12-04）**
- 启动制品校验、扩大后的禁公网扫描、OTLP SDK 前置检查与前端路由代码分割已落地；最终离线验收通过。
- Docker 基础镜像仍为远程 `python:3.12-slim` / `node:22-alpine` / `nginx:alpine` / `otel/opentelemetry-collector`，与 PRD §5.3 的本地构建要求仍有偏差。
- 前端仍有大 chunk（评测页约 1.04 MB），Element Plus 与 ECharts 未按需加载；无浏览器 E2E。
- 真实 OTel Collector→后端链路未验证；OTLP exporter SDK 已安装，但 collector 二进制未构建。

**Option 1 后续结果（2026-12-04）**
- 已联网 clone 并固定 commit：FastMCP、Graphiti、VideoPipe、mcp-toolbox、airbyte、kafka、minio、qdrant、opentelemetry-collector、ScaleCUA；OpenCUA AgentNetTool submodule 已补齐。
- FastMCP、Graphiti、vus 已完成本地 editable 安装；MCP 2.x API 命名变更已适配；`mcp` / `graphiti-core` 公网 pip 声明已从 `pyproject.toml` 移除。
- 生产 SDK `aiokafka`、`minio`、`graphiti-core`、OTLP exporter 已安装；`vendor/wheels` 现有 89 个 wheel，`vendor/npm/.pnpm-store` 约 175 MB。
- `opencv-python-headless` 已安装到 venv 且 `import vus` 成功，但该 47.8 MB wheel 因网络中断未进入 `vendor/wheels`；干净机离线安装 vus 仍需补该 wheel。
- Go/Java/Gradle 工具链缺失，VideoPipe 未产出 Python 绑定，mcp-toolbox/minio/otelcol/kafka/airbyte/qdrant 未产出可运行二进制；生产启动制品校验会拒绝这些 `cloned` 状态。
- Docker 基础镜像与真实 OTel Collector 后端仍未本地构建；未在干净机器或断网命名空间完成全量重建。
- 当前仍不能对外宣称为“完整生产产品”；解除剩余阻塞后必须重新执行 P4/P5 验收。

**双登录完成后的新增/剩余风险（2026-12-04）**
- 用户名密码与 OIDC 双登录已落地：PBKDF2 本地用户库、短期 HS256 平台 JWT、`CompositeIdentityProvider`、Admin API `/api/v1/auth/password` 与前端双模式登录页均已通过测试。
- 登录成功/失败目前未写入审计表，也未做失败次数限制、账号锁定或 MFA；上线前需补齐登录安全审计与暴力破解防护。
- `config/users.json` 仅用于开发/评测；生产必须挂载外部用户库、轮换 `PLATFORM_PASSWORD_JWT_SECRET`，并通过外部流程生成 PBKDF2 摘要。
- 平台 JWT 与 OIDC token 共用 Bearer 入口，但 token 来源未写入 `Identity`；若需要按登录方式审计，需扩展身份模型。

**代码未落地功能补齐后的状态更新（2026-12-05）**

以下此前"声称已实现但代码缺失"或明确未实现的代码级风险已关闭，均通过全量 88 项 pytest 与前端 `pnpm --offline build` 验证：

- 生产 OIDC fail-closed：`identity_provider_from_env()` 与 `RuntimeConfig.validate()` 现在都强制 `PLATFORM_OIDC_ISSUER` / `PLATFORM_OIDC_AUDIENCE`。
- `Identity` 增加 `source` 字段（password / oidc / development），本地 JWT 的 claim 中持久化来源。
- 生产环境强制 `PLATFORM_USER_STORE` 指向外部用户库，拒绝默认 `config/users.json`。
- SSE 由 `create_sse_app()` 返回带 Bearer 中间件的 ASGI 应用，`run_sse()` 通过 uvicorn 托管该应用。
- `AuthExpiredAdapterError` 触发按来源注册的凭据刷新并重试一次；无注册时 fail-closed。
- `degraded` 增加健康探针入口，且按本次 query 命中事件的 source_id 裁剪降级来源。
- OTel 生产使用 OTLP gRPC exporter（`configure_production_otel`），在生产工厂中接线。
- Graphiti 生产客户端工厂 `build_graphiti_memory()` 接入 `create_gateway()`，开发环境仍用内存后端。
- 登录审计、失败计数与账号锁定：`LoginSecurity` 写入 audit 表，锁定窗口内返回 429；MFA 仍委托用户中心 OIDC，不在本平台重复实现。
- 前端时间轴视图（按日分组 + 详情抽屉）与数据源管理页（增删改 + 重连）落地，后端补对应 CRUD/reconnect 接口。
- 前端 `manualChunks` 拆分 + ECharts 按需引入 + Element Plus 组件级按需注册（零新依赖，离线缓存无 `unplugin-vue-components`）：入口包 1.04 MB → 8.27 kB，ECharts 1.04 MB → 456 kB，Element Plus JS 1.04 MB → 498 kB、CSS 363 kB → 178 kB；500 kB 构建告警已消除。
- 注入防护增加 NFKC 归一化、零宽/控制字符剔除、base64 与 `\\u` 编码串解码检测。
- 配置热重载：`ConfigReloader.reload()` 从环境重建配置并报告需重建的运行时字段，生产配置失效时 fail-closed。

**语义层与策略编辑闭环完成后的状态更新（2026-12-05）**

- `SemanticsView.vue` 支持编辑展示名、别名、单位、置信度与结论模板，并提供字段血缘抽屉；口径字段只读，变更需升 `metric_urn` 版本新增指标。
- `PUT /api/v1/metrics` 经 `SemanticRepository.update_metric()` 原子写回 `semantics/metrics.yaml`；口径字段变更与非法字段值均返回 400。
- `PoliciesView.vue` 支持 scope/视图增删改与未保存状态提示；`PATCH /api/v1/policies` 整体替换并原子写回 `config/policies.yaml`。
- 新增 3 项 Admin API 持久化测试，全量 pytest 从 88 项增至 91 项；`pnpm --offline build` 通过。

仍未关闭（非纯代码可解，需工具链/环境/外部许可）：
- 组件二进制产物（Kafka/MinIO/Qdrant/VideoPipe/OTel Collector）、Go/Java/C++ 工具链与非 Windows 构建环境。
- `vendor/wheels` 缺 opencv-python-headless wheel，干净机离线重建未验证。
- Docker 基础镜像仍是远程镜像；真实 collector→后端导出与 Graphiti 服务联调未做。
- 浏览器 E2E 未做；Element Plus 通过 `web/src/element-plus.ts` 手动按需注册（离线缓存无 `unplugin-vue-components`，未新增依赖）。
- `PRD §12 R1–R6` 外部许可与协议核实。

**Why:** 用户明确要求"记录所有未覆盖的风险"，且 PRD 在 M1、M2、M3 后持续更新，既有实现可能已不满足新约束；这些风险不可从当前代码或 git 历史推导。
**How to apply:** 每个里程碑/阶段收尾时对照此清单更新；剩余阻塞需要 Go/Java 工具链、opencv wheel、本地 Docker 基础镜像与真实组件联调环境。


**阶段 2 语义层完成后的状态更新（2026-12-15）**

- 已落地 AI-Ready 语义层：`semantics/ontology.yaml`（实体/属性/关系/规则/动作，版本发布与归档）、
  `semantics/views.yaml`（维度与指标视图）、`core/semantic_layer/compiler.py`（确定性语义编译器、
  参数化查询 AST、受控执行器、计划持久化与回放）；`SemanticResolver` 与 `query_timeseries` 已接入，
  Admin API 增加 ontology/versions、metrics/{urn}/versions、dimensions、metric-views、semantic/* 端点，
  前端语义层页扩展为四个标签页。评测 `check_phase2.py` 15 项全部 `[PASS]`，全量 pytest 159 passed，
  前端 `pnpm --dir web build` 通过。
- 仍未关闭（与阶段 2 无关）：阶段 3 真实向量/混合检索与 Volume/vus/OpenCUA 真实管线（模型端点按规划暂缓，
  检索质量不验收）、阶段 4 质量引擎与治理 Agent、阶段 5 连接器框架/声明式管线/DAG/CI-CD Bundle、
  阶段 6 多 Agent/workspace_rule/四层记忆与安全加固、阶段 7 BI 看板/完整 compose 与 OTLP exporter、
  `vendor/wheels` 缺 `opencv-python-headless`、浏览器 E2E、连接器/基础设施本地二进制构建（缺 Go/Java/C++ 工具链）、
  PRD §12 R1–R6 外部许可核实。

**Why:** 用户明确要求记录所有未覆盖风险；阶段 2 已按"数据模型 + 持久化 + API + 前端 + 治理接入 + 测试 + 文档 + 评测项"交付。
**How to apply:** 后续阶段收尾时继续追加小节，不要覆盖历史结论。

**阶段 3 检索与 Volume 完成后的状态更新（2026-12-15）**

- 已落地混合检索与多模态接入：`config/retrieval.yaml`（embedding/rerank/hybrid 权重/候选与 top_k）、
  `core/retrieval/`（provider 协议、HTTP 与离线确定性基线、SQLite 向量索引、混合检索器、运行时装配）、
  生产 `KafkaEventStore` 移除 `[0.0]` 占位接入 Qdrant 向量写入/检索与重排、`search_context` 走租户+ACL 预过滤
  混合检索并记录越权统计与审计；`VolumeStore` 与 `volume_media` 适配器替代桩，Admin 新增 retrieval/volumes 端点，
  前端新增 `/retrieval` 与 `/volumes` 页面；`PLATFORM_VIDEO_BACKEND`/`PLATFORM_CUA_BACKEND` 支持 baseline 标签，
  选 vus/opencua 且本地制品缺失时 fail-closed。评测 `check_phase3.py` 17 项全部 `[PASS]`（含 5 条查询召回/精度、
  零权限泄漏、行/列策略、token 预算、Volume 端到端），全量 pytest 与前端构建通过。
- 仍未关闭（与阶段 3 无关）：真实 embedding/rerank 模型质量验收（模型端点按用户决定暂缓，当前仅验收框架与权限过滤）、
  vus/OpenCUA 真实后端制品与 `opencv-python-headless` wheel、阶段 4 质量引擎与治理 Agent、阶段 5 连接器框架/
  声明式管线/DAG/CI-CD Bundle、阶段 6 多 Agent/workspace_rule/四层记忆与安全加固、阶段 7 BI 看板/完整 compose 与
  OTLP exporter、浏览器 E2E、连接器/基础设施本地二进制构建（缺 Go/Java/C++ 工具链）、PRD §12 R1–R6 外部许可核实。

**Why:** 用户明确要求记录所有未覆盖风险；阶段 3 按"数据模型 + 持久化 + API + 前端 + 治理接入 + 测试 + 文档 + 评测项"交付。
**How to apply:** 后续阶段收尾时继续追加小节，不要覆盖历史结论。

**阶段 4 质量引擎与治理 Agent 完成后的状态更新（2026-12-15）**

- 已落地数据质量闭环：`config/quality_rules.yaml`（6 条声明式规则、质量 fact 有效期、5 种漂移阈值）与 `core/quality/`
  （`models.py`/`rules.py`/`drift.py`/`engine.py`/`store.py`/`governance_agent.py`/`service.py`）；5 类规则（completeness/
  freshness/uniqueness/validity/consistency）、5 种漂移（ks/psi/wasserstein/chi_square/js）、字段剖析、告警与阻断、
  质量 fact（`qfact-*`，`urn:metric:quality_<type>:v1`，带 provenance 与有效期）、确定性治理 Agent（PII 检测、规则推荐、
  元数据补全、根因诊断，建议需人工 accept）；网关对阻断事件拒绝并写审计（不降级返回部分数据），质量 fact 过期返回
  `FACT_EXPIRED`；Admin 新增 `/api/v1/quality/*` 端点，前端新增 `/quality` 页面（四标签）。评测 `check_phase4.py` 12 项
  全部 `[PASS]`（已纳入 `scripts/verify_offline.sh`），全量 pytest 与前端构建通过。
- 仍未关闭（与阶段 4 无关）：真实 embedding/rerank 模型质量验收（模型端点暂缓）、vus/OpenCUA 真实后端制品与
  `opencv-python-headless` wheel、阶段 5 连接器框架/声明式管线/DAG/CI-CD Bundle、阶段 6 多 Agent/workspace_rule/
  四层记忆与安全加固、阶段 7 BI 看板/完整 compose 与 OTLP exporter、浏览器 E2E、连接器/基础设施本地二进制构建
  （缺 Go/Java/C++ 工具链）、PRD §12 R1–R6 外部许可核实。

**Why:** 用户明确要求记录所有未覆盖风险；阶段 4 按"数据模型 + 持久化 + API + 前端 + 治理接入 + 测试 + 文档 + 评测项"交付。
**How to apply:** 后续阶段收尾时继续追加小节，不要覆盖历史结论。

**阶段 5 声明式管线、DAG 调度与 Bundle 完成后的状态更新（2026-12-15）**

- 已落地数据工程闭环：`config/connectors.yaml` 与 `config/pipelines.yaml` 声明式配置（缺失/非法 fail-closed），
  `core/pipeline/`（`models.py`/`connectors.py`/`stores.py`/`dag.py`/`schedule.py`/`engine.py`/`store.py`/`service.py`/`bundle.py`）：
  连接器框架（volume/file/http，机密仅用 `*_env`/`token_env`，路径穿越拒绝）、ODS/DWD/DWS/DIM/ADS 分层变换
  （select/rename/cast/filter/derive/dedup/aggregate/limit/join）、7 类 expectations（fail 阻断物化且不覆盖旧表并写
  质量告警，warn 仅告警）、同 `logical_date` 幂等与 SQLite 事务化物化表、跨管线依赖闭包/拓扑 DAG 与失败下游跳过、
  5 字段 cron 调度器 tick 与槽位幂等、CI/CD Bundle 校验和导出/离线校验 CLI；Admin 新增 `/api/v1/pipelines/*` 与
  `/api/v1/connectors/*`，前端新增 `/pipelines` 页面（四标签）；评测 `check_phase5.py` 12 项全部 `[PASS]`（已纳入
  `scripts/verify_offline.sh`），全量 pytest 与前端构建通过。
- 仍未关闭（与阶段 5 无关）：真实 embedding/rerank 模型质量验收（模型端点暂缓）、vus/OpenCUA 真实后端制品与
  `opencv-python-headless` wheel、Airbyte 等重型外部连接器本地构建制品接入、调度器常驻守护/分布式锁（当前为外部
  触发的确定性 tick）、阶段 6 多 Agent/workspace_rule/四层记忆与安全加固、阶段 7 BI 看板/完整 compose 与 OTLP
  exporter、浏览器 E2E、连接器/基础设施本地二进制构建（缺 Go/Java/C++ 工具链）、PRD §12 R1–R6 外部许可核实。

**Why:** 用户明确要求记录所有未覆盖风险；阶段 5 按"数据模型 + 持久化 + API + 前端 + 治理接入 + 测试 + 文档 + 评测项"交付。
**How to apply:** 后续阶段收尾时继续追加小节，不要覆盖历史结论。

**阶段 6 多 Agent、Memory 与安全加固完成后的状态更新（2026-12-15）**

- 已落地 Agent 协作与安全闭环：`config/agents.yaml`（子 Agent/流水线，白名单工具与非提权只读 scope 校验）、
  `config/workspace_rules.yaml`（工作区规则/版本）、`config/security.yaml`（熔断阈值、双引擎、AST 上限、HITL 动作）；
  `core/agents/`（模型、YAML 存储、SQLite 审批/运行/记忆存储、四层记忆与 AgentService：受控工具调用、scope 校验、
  令牌签发、流水线与 `fact_id` 串联、Owner 审核原子决策、HITL、情景记忆）；`core/security/`（三要素熔断持久化、
  双引擎注入检测、AST LIMIT 护栏、安全服务）；网关接入双引擎检测与熔断错误映射；Admin 新增 `/api/v1/security/*`、
  `/api/v1/agents*`、`/api/v1/agent-pipelines*`、`/api/v1/workspace-rules*`、`/api/v1/approvals*`、`/api/v1/memory*`；
  前端新增 `/agents` 页面（五标签）。评测 `check_phase6.py` 13 项全部 `[PASS]`（已纳入 `scripts/verify_offline.sh`），
  全量 pytest `206 passed`，前端构建通过。
- 仍未关闭（与阶段 6 无关）：阶段 7 BI 问数/钻取与看板、完整 compose 服务与 OTLP exporter（当前仅 debug）、
  `vendor/wheels` 缺 `opencv-python-headless` wheel 导致干净机离线重建未验证、vus/OpenCUA 真实后端制品、
  真实 embedding/rerank 模型质量验收（模型端点暂缓）、Airbyte 等重型连接器本地制品、调度器常驻守护/分布式锁、
  浏览器 E2E、连接器/基础设施本地二进制构建（缺 Go/Java/C++ 工具链）、PRD §12 R1–R6 外部许可核实。

**Why:** 用户明确要求记录所有未覆盖风险；阶段 6 按"数据模型 + 持久化 + API + 前端 + 治理接入 + 测试 + 文档 + 评测项"交付。
**How to apply:** 后续阶段收尾时继续追加小节，不要覆盖历史结论。

**阶段 7 BI 问数、生产编排与 OTLP 导出链路完成后的状态更新（2026-12-15）**

- 已落地 BI 与生产化闭环：`core/bi/`（`models.py`/`store.py`/`service.py`）提供自然语言问数、图表自动推荐与显式覆盖、
  指标下钻、查询历史与仪表盘 CRUD/刷新，持久化于 `PLATFORM_DATA_DIR/bi.db` 并按租户隔离；问数复用语义查询的
  `run_semantic_query`（视图/资产 ACL、列 mask、provenance、计划回放）；语义编译器新增显式 `filters`/`limit`
  （默认 100、上限 1000）且回放哈希一致；Admin API 新增 `GET /api/v1/health` 与 `/api/v1/bi/*`；前端新增 `/bi`
  （`BiView.vue` 四标签 + `BiChart.vue` ECharts 图表）；开发账号 `admin` 增加 `sales:read`/`timeseries:read`。
  OTLP：`core/governance/audit.py` 支持 `OTEL_EXPORTER_OTLP_ENDPOINT` 驱动的真实 OTLP gRPC 导出（`BatchSpanProcessor`），
  collector 经 `OTEL_BACKEND_ENDPOINT` 转发到 Tempo；compose 重写并新增 `production` profile
  （kafka/minio/qdrant/graphiti/falkordb/tempo）、`infra/tempo-config.yaml` 与 `web/nginx.conf`。评测
  `check_phase7.py` 10 项全部 `[PASS]`（已纳入 `scripts/verify_offline.sh`），全量 pytest `213 passed, 2 warnings`，
  `pnpm --dir web build` 通过。
- **容器镜像构建与运行 smoke（2026-12-15）**：`docker compose --project-directory infra build admin-api web` 构建成功；
  运行 `infra-admin-api:latest` 容器 5 秒内 `/api/v1/health` 返回 200（`{"status":"ok","service":"admin-api"}`），
  `infra-web:latest` 容器 nginx 返回 200 与前端 `<title>领域数据工程化平台</title>`。构建过程中发现并修复了 4 个镜像运行时
  缺口：(1) 阿里云镜像 `pip install uv` 会装到 `uv==0.1.12`（无 `uv sync`），固定为 `uv==0.11.33`；(2) 运行时依赖
  `mcp` 来自 `third_party/fastmcp`（不在 `uv.lock`），改为复制本地源码并以 `UV_DYNAMIC_VERSIONING_BYPASS=2.3.1.dev20+77001c96`
  可编辑安装（slim 镜像无 git）；(3) 检索/连接器运行时导入 `httpx`（`pyproject.toml` 仅列在 dev 组），镜像补装
  `httpx>=0.28,<1`；(4) `web/nginx.conf` 改为 `resolver 127.0.0.11` + 变量 `proxy_pass`，避免 admin-api 未启动时
  nginx 直接退出。构建依赖 `docker.1ms.run` 与阿里云 PyPI 镜像，当前网络下耗时可达数分钟至十余分钟且偶发
  EOF/超时，需要重试；`otel-collector` 镜像与 `production` profile 服务仍未本地构建/联调。
- **浏览器 E2E 已执行（本地开发服务器，headless）**：使用 `agent-browser 0.27.0` 以独立 `PLATFORM_DATA_DIR`
  （`.runtime/e2e_data`）启动 Admin API 与 `pnpm --dir web dev`，通过密码登录 `admin / admin123`，清空 console/errors 后
  遍历全部 12 个路由（`/`、`/sources`、`/semantics`、`/policies`、`/assets`、`/volumes`、`/retrieval`、`/quality`、
  `/pipelines`、`/agents`、`/bi`、`/traces`）均正常渲染；写操作覆盖：新增数据源 `e2e:orders` 并刷新后保持、BI 提问
  `各区域订单金额`（2 行）+ 选行下钻 `device_id`（过滤 `区域=北美区`，1 行）+ 查询历史刷新后保持、创建仪表盘
  `销售经营看板`（2 个 widget）并刷新数据、刷新后保持、创建 Volume `e2e.demo.raw` 并刷新后保持、登记
  `frames/day2.jsonl` 并摄入（HTTP 200）、质量页“运行全部规则”（页面结果更新）、智能体页“写入记忆”（HTTP 201）。
  E2E 发现并修复了一处前端缺陷：`web/src/element-plus.ts` 未注册 Element Plus 的 `v-loading` 指令，导致多个页面
  出现 console warning `Failed to resolve directive: loading`；已注册 `ElLoading` 及 loading 样式，修复后全页面复走
  console 仅剩 Vite debug 日志、无 warning/error，前端重新构建通过。本地截图保存在 `.runtime/e2e_bi.png` 与
  `.runtime/e2e_bi_dashboard.png`（已被 Git 忽略）。
- **E2E 中仍暴露的未关闭项**：(1) 管线页“执行 DAG”在全新隔离数据目录下按 fail-closed 正确显示失败——默认连接器引用
  Volume 文件 `sales/business/orders/orders.jsonl` 不存在；同时 Volume UI 创建 `sales/business/orders` 被后端 400 拒绝
  （Volume 命名空间格式与连接器 `config.volume` 字符串不一致），因此目前无法仅通过前端为默认管线准备该输入，需统一
  命名规则或提供种子/API 入口；DAG 成功路径仍由测试与评测覆盖，未在浏览器中成功跑通。(2) 未测试 OIDC 浏览器登录流程
  （本地仅验证密码登录）。(3) 未测试真实浏览器中语义层版本创建与策略保存（会写回仓库 YAML，E2E 有意未触发以免污染
  仓库，由 pytest/评测覆盖）。
- **仍未关闭（阶段 7 之外或环境阻塞）**：干净机离线重建仍缺 `opencv-python-headless` wheel（本机 uv/pip 缓存与 `vendor/`
  均无，且禁止公网安装）；`production` profile 的 kafka/minio/qdrant/graphiti/falkordb/tempo 镜像与 Graphiti 服务未在
  本地拉取/构建/联调（Graphiti 还需 `PLATFORM_GRAPHITI_LLM_API_KEY`）；真实 OTel Collector → Tempo 容器链路未实测
  （真实 OTLP gRPC 导出已用本地 gRPC collector 在测试中验证收到 span）；`infra/Dockerfile.api` 的 OTLP exporter、
  本地 `third_party/fastmcp`（版本旁路固定）与 `httpx` 依赖在构建期经阿里云镜像/本地源码安装，未全部写入
  `pyproject.toml`/`uv.lock`（`httpx` 仍在 dev 组、`mcp` 依赖本地 clone），纯离线构建该镜像需补充本地 wheel/缓存或
  调整依赖声明与锁文件；真实 embedding/rerank 模型质量验收（模型端点暂缓）、vus/OpenCUA 真实后端制品、Airbyte 等重型连接器
  本地制品、调度器常驻守护/分布式锁、连接器/基础设施本地二进制构建（缺 Go/Java/C++ 工具链）、PRD §12 R1–R6
  外部许可核实。

**LoginOne OIDC 登录集成（2026-12-16）**

- 已完成：`web/src/views/LoginView.vue` 企业 OIDC 入口对接 LoginOne（`http://localhost:5173` 门户、后端 `http://localhost:3000`），
  在 LoginOne 注册平台客户端（回调白名单含 `localhost/127.0.0.1:5174/oidc/callback`）；平台 `OidcIdentityProvider` 兼容
  LoginOne 无 `kid` 的 RS256 令牌（JWKS 多密钥遍历验签）与无 `tenant` claim（`PLATFORM_OIDC_DEFAULT_TENANT`），前端回调支持
  IdP `error` 参数。已验证：真实登录页 → LoginOne `oidc_ctx` 横幅显示“领域数据工程化平台” → 账号密码登录 → 授权确认页
  展示请求 scopes → 授权后回调地址生成 `code/state`；使用真实 LoginOne 令牌调用 `OidcIdentityProvider.resolve` 得到
  `tenant=acme` 与完整平台 scopes；`tests/test_oidc_identity.py` 覆盖无 `kid` + 默认 tenant 与 RS256 验签。
- 未关闭：浏览器侧“回调页用 code 换 token 并进入平台首页/受保护接口”的完整 E2E 未在本次运行中完成（本地平台前后端后台任务被
  用户取消后未再启动）；需同时启动平台 API（带上述 `PLATFORM_OIDC_*` 环境变量）与前端 dev（读取 `web/.env.local`）后复测一次。
  LoginOne 本地 `client_id` 配置在 `web/.env.local`（Git 忽略），未写入仓库；其他环境部署需按 runbook 重新注册客户端。
  LoginOne 授权端点不做 scope 子集校验，平台请求所需 scope 会被原样签入令牌，接入新 IdP 时需在 IdP 侧限制允许 scope。

**Why:** 用户明确要求记录所有未覆盖风险；阶段 7 按“数据模型 + 持久化 + API + 前端 + 治理接入 + 测试 + 文档 + 评测项”交付，并如实记录 E2E 与离线重建结果。
**How to apply:** 后续阶段收尾时继续追加小节，不要覆盖历史结论；未验证项不得在交接文档中写成已通过。
