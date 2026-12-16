# build-data-4-agent

领域数据工程化平台：把时序数据、视频流、Computer use 轨迹、业务系统与 API 数据
统一转换为"可信上下文"，通过 MCP Context Gateway 供 AI Agent 消费。

完整技术方案见 [`领域数据工程化平台.md`](领域数据工程化平台.md)。

## 当前状态：M0 + M1 + M2 + M3 已完成

### M0 最小闭环

- [x] `contracts/` 四个契约文件已冻结（`unified_event` / `context_package` /
  `compressed_segment` / `mcp_tools.yaml`）
- [x] 适配器 SDK + 事件归一（双时间轴强制校验）
- [x] MCP Context Gateway：7 个白名单工具，无 `execute_sql`
- [x] 权限网关：opaque token → scope 映射、tenant 强制隔离、拒绝留审计
- [x] OTel span + 结构化审计日志
- [x] 契约运行时校验（jsonschema）

### M1 语义 + 时序

- [x] `semantics/*.yaml`：2 类实体 + 5 个核心指标 + 字段映射，全部纳入 Git
- [x] 自然语言 → 指标 URN → 真实数值聚合 → 带字段血缘的 fact
- [x] 时序压缩器：10080 点压到 ≤400 tokens，异常段保留原始精度
- [x] `explain_provenance` 展开到源字段
- [x] bi-temporal 协议 + Graphiti 生产适配器 + 内存测试后端

### M2 视频 + CUA

- [x] `third_party/` 本地 clone 登记（vus / OpenCUA 固定 commit，VideoPipe 仅登记）
- [x] §7.4 异步 `Compressor` 协议
- [x] 视频压缩器：30 分钟 → ≤30 代表帧 + 对齐字幕 + token 估算，关键事件保留
- [x] CUA 压缩器：动作归约 + 状态-动作匹配 + 版本化过滤策略
- [x] `describe_video` / `replay_trajectory` 真实实现，支持任意 step 范围

### M3 生产加固与闭环

- [x] Prompt injection 防护 + 8 条红队用例
- [x] 调用轨迹回流 bi-temporal 记忆，并影响后续召回排序
- [x] FastAPI Admin API `/api/v1`（与 MCP 共享权限网关和语义层）
- [x] 五项评测指标 + Vue 评测看板
- [x] OTel 覆盖 MCP → 语义层 → 存储全链路
- [x] MANIFEST v2 + 四个离线脚本 + 本地 build 镜像配置

## 快速开始

```bash
# 本地debug
.venv/Scripts/python.exe .runtime/start_server.py
pnpm --dir web dev --host 127.0.0.1 --port 5174 --strictPort


```

```bash
uv sync
uv run pytest -v
uv run python evaluations/runners/check_m0.py
uv run python evaluations/runners/check_m1.py
uv run python evaluations/runners/check_m2.py
uv run python evaluations/runners/check_m3.py

# 本地组件与离线交付
bash scripts/clone_third_party.sh
bash scripts/build_third_party.sh
bash scripts/verify_offline.sh
bash scripts/dev_up.sh
```

## 架构约束

1. Agent 永远只和 `MCP Context Gateway` 对话；其余都是内部实现细节。
2. 连接器走集成（Airbyte / MCP Toolbox / 官方时序 MCP），不自研。
3. `event_time`（事实发生）与 `ingest_time`（系统获知）分离，检索默认按前者。
4. 每条 fact 必须带 `provenance` 与 `valid_from/valid_to`，否则不允许返回。
5. "只读"不等于权限边界；越权必须拒绝并写审计，不允许降级返回部分数据。

## 目录

```
contracts/   冻结的 JSON Schema 与工具白名单
semantics/   声明式实体 / 指标 / 字段映射 / 轨迹过滤策略
core/        adapter_sdk / normalization / semantic_layer / compression /
             temporal_memory / context_gateway / governance
adapters/    五个源的适配器（业务 / 视频 / CUA 为离线夹具）
third_party/ 本地 clone 组件 + MANIFEST v2（固定 commit）
core/admin_api/ FastAPI /api/v1
core/governance/ 注入防护 / 轨迹回流 / 评测指标
web/         Vue 3 + TypeScript 前端五页
scripts/     clone / build / verify_offline / dev_up
infra/       docker-compose + 本地 Dockerfile + OTel 配置
vendor/      wheels / npm 离线缓存
evaluations/ 里程碑评测集与执行器
docs/        architecture / runbook / licenses / decisions
```

## 已知限制

- 事件存储与 payload 存储为内存实现，进程重启后丢失；生产替换为 Kafka + S3。
- 身份为静态 token 映射；生产替换为可信 IdP。
- 指标解析仍是关键词匹配（走别名表），未接向量检索。
- Graphiti 适配器未与真实 Neo4j/FalkorDB + LLM 联调；测试走同协议内存后端。
- 时序压缩器异常召回依赖 z-score 阈值，缺客观指标（PRD R7）。
- vus 本地安装缺 cv2 运行依赖；视频/CUA 默认走离线夹具，真实组件只验证导入与 schema。
- AgentNetTool submodule 只部分检出；VideoPipe、Kafka、MinIO、Qdrant、OTel Collector 未本地构建。
- FastMCP 与 Graphiti 仍来自公网 pip，MANIFEST 标记 NONCOMPLIANT，待整改。
- §5.1 适配器重试/降级、`degraded: true` 仍未实现。
- 完全断网尚未在隔离网络命名空间验证；四个脚本提供能力但未全量实跑。
- PRD §12 的 R1–R6（许可 / 协议核实）尚未完成，投产前必须确认。
