# ADR-002: M1 语义层声明化、压缩器自研、Graphiti 双后端

- 状态：已采纳（M1）
- 日期：2026-12-03

## 背景

PRD §6 要求业务语义声明式定义并纳入 Git，Agent 不得直连裸 schema；
§7.1 要求把 10080 点压到 ≤400 tokens 且异常段不漏；
§5.2 要求复用 Graphiti 的 bi-temporal 模型，不另建时间逻辑。

## 决策

1. 指标/实体/字段映射全部放 `semantics/*.yaml`，Python 只读不硬编码。
   口径变更新增 metric_urn 版本或新增映射行（带 `valid_from`），不覆盖历史。
   一个指标查询生成一个聚合 fact，`value` 由映射字段真实计算得出。
2. 时序压缩器自研于 `core/compression/timeseries/`：原始点 → 分钟桶 → 小时桶 →
   天桶；全局 z-score + 小时局部 z-score 检测异常段；异常段保留原始精度，
   其余只留聚合摘要；输出 `token_estimate`，按 token 预算逐级抽稀。
3. bi-temporal 定义成 `TemporalMemory` 协议：`valid_from/valid_to` 是事实有效期，
   `recorded_at` 是系统获知时间。生产用 `GraphitiTemporalMemory`（官方
   `graphiti-core`，`add_episode` 写 `reference_time`，`search` 读），
   测试/本地用 `InMemoryTemporalMemory`。两者协议一致，不另造时间语义。
4. Graphiti 依赖设为可选 extra（`uv sync --extra graphiti`），因为需要外部图数据库
   与 LLM 凭据；未安装时适配器 fail-closed 抛业务异常。
5. "当时知道什么"通过内部方法 `recall_as_known_at` 按 `recorded_at` 过滤，
   不新增 MCP 工具，保持 §4.3 的七工具白名单不变。

## 备选

- 把指标口径写进 Python：改口径需发版，违反 C4。
- 用 STL 做变点检测：需要额外科学计算依赖；当前用标准库 z-score，验收段可复现。
- 测试也强依赖 Graphiti：需要 Neo4j/FalkorDB + LLM key，CI 不可重复。
- 为 bi-temporal 新增 MCP 工具：会破坏已冻结的七工具白名单。

## 后果

- 正面：M1 四项 DoD 可在无外部服务环境验证；业务语义可审计、可回滚。
- 负面：压缩器的异常召回依赖阈值调优，缺乏客观指标（PRD R7），
  需靠评测集持续迭代。
- 风险：Graphiti 适配器尚未与真实 Neo4j/FalkorDB + LLM 联调；
  生产上线前必须完成 PRD §12 的 R1–R6 核实。
