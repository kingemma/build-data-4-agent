# ADR-013 阶段 3：混合检索与 Volume 多模态接入

## 背景

阶段 2 完成后，检索链路仍是占位实现：生产 `KafkaEventStore` 以 `[0.0]` 向量占位，无 embedding/rerank provider，
无边车式租户与 ACL 预过滤，`search_context` 只做词面/内存匹配；Volume 文件与 vus/OpenCUA 多模态管线仍为桩。
本期范围按规划只做框架与权限过滤，不验收真实模型检索质量（模型端点由用户决定暂缓）。

## 决策

1. **检索配置声明化**：新增 `config/retrieval.yaml`（embedding/rerank/hybrid 权重、`candidate_k`/`top_k`/
   `min_vector_score`），`core/retrieval/config.py` 加载缺失/非法 fail-closed；端点与密钥只走环境变量
   （`PLATFORM_EMBEDDING_*` / `PLATFORM_RERANK_*`），URL 一旦配置即启用 HTTP provider。
2. **可插拔 provider**：`EmbeddingProvider`/`Reranker` 协议，离线条线为 `LocalHashEmbeddingProvider`
   （特征哈希 + L2 归一化）与 `LexicalReranker`，HTTP provider 为 OpenAI 兼容 `/v1/embeddings` 与
   `results[].index/relevance_score` 重排，维度自适应（HTTP 路径不强制 256 维）；传输层可注入 `httpx` transport 便于测试。
3. **混合检索与过滤顺序**：`HybridRetriever` 按 keyword + vector + rerank 加权融合；候选先在 `VectorIndexStore`
   的 SQL 层按 `tenant`/`as_of` 与 scopes ⊆ 允许集合预过滤，再在网关层做事件 ACL 与行策略 `can_read_payload` 过滤，
   最后只对剩余候选 rerank。`min_vector_score` 只用于纯向量召回；`local_hash` 向量召回受词面门槛约束以避免哈希冲突噪声。
   越权候选计入 `denied_scope`/`denied_row` 并写审计，不降级返回部分数据。
4. **向量索引持久化**：`VectorIndexStore` 使用 SQLite（`PLATFORM_DATA_DIR/retrieval_index.db`，表 `retrieval_vectors`，
   主键 `(tenant, doc_id)`），事件入库时同步 upsert；生产 `KafkaEventStore` 移除 `[0.0]` 占位，写入/查询 Qdrant 时
   携带 tenant/scopes/event_time/text payload，并复用同一 embedding/lexical/rerank 融合逻辑。
5. **Volume 目录与接入管线**：`core/catalog/volume.py` 的 `VolumeStore` 以 `manifest.json` + `blobs/<sha256>`
   持久化内容寻址文件，路径规范化拒绝 `..`、绝对路径与 `:`；`adapters/volume_media` 将 JSON/JSONL 转为事件
   （确定性 ULID、`volume://` payload_ref），替代内存桩；视频/CUA 压缩器暴露 `backend` 标签，`PLATFORM_VIDEO_BACKEND`/
   `PLATFORM_CUA_BACKEND` 选本地制品缺失时 fail-closed（`OPENCUA_UNAVAILABLE` 等）。
6. **Admin 内部接口与权限**：新增 `/api/v1/retrieval/status|search|reindex` 与 `/api/v1/volumes*` 端点，
   `reindex`/写 Volume 需 `admin:write`，检索沿用 `search_context` scope 或 `admin:read`；所有拒绝/写操作写审计
   （`retrieval_search`/`retrieval_reindex`/`volume_register`/`volume_upload`/`volume_delete`/`volume_ingest`/`volume_list`）。
   MCP 工具白名单保持冻结的 7 个工具，未新增工具。
7. **前端接入**：新增 `/retrieval` 与 `/volumes` 页面，全部通过 `/api/v1` 调用，无直连存储。

## 备选方案

- 继续用占位向量 `[0.0]` 并在网关内存里做词面过滤：无法满足向量召回、租户预过滤与 Qdrant 生产路径要求，放弃。
- 引入外部 embedding 库或本地模型推理：离线约束与工具链不可用，且模型端点由用户决定暂缓；以协议 + HTTP provider
  预留扩展点，默认确定性基线，放弃内置模型。
- 在网关层先召回再统一过滤：会把越权候选暴露给 rerank/模型，扩大泄露面并浪费预算；改为索引层 + 网关层两级预过滤。

## 后果

- 检索质量指标只在配置了真实 embedding/rerank 端点后才有意义；当前评测只验收框架正确性、召回/精度与零越权泄漏。
- 生产向量存储为 Qdrant（通过 `KafkaEventStore`），开发/评测为 SQLite 向量索引；两者共享融合与过滤语义。
- vus/OpenCUA 真实后端、`opencv-python-headless` wheel 与浏览器 E2E 仍未落地，保持阻塞记录在 `docs/uncovered_risks.md`。
- 后续阶段（质量引擎接线、多 Agent 记忆）应复用 `core/retrieval` 与 `VolumeStore`，不要另起检索逻辑。
