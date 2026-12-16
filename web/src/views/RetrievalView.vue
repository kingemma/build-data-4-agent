<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  getRetrievalStatus, reindexRetrieval, searchRetrieval,
  type RetrievalSearchResult, type RetrievalStatus,
} from '../api/client'

const status = ref<RetrievalStatus | null>(null)
const result = ref<RetrievalSearchResult | null>(null)
const query = ref('')
const asOf = ref('')
const limit = ref<number | undefined>(undefined)
const loading = ref(false)
const searching = ref(false)
const reindexing = ref(false)
const errorMessage = ref('')

async function loadStatus(): Promise<void> {
  loading.value = true
  try {
    status.value = await getRetrievalStatus()
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载检索状态失败'
  } finally {
    loading.value = false
  }
}

async function runSearch(): Promise<void> {
  const term = query.value.trim()
  if (!term) {
    ElMessage.warning('请输入检索词')
    return
  }
  searching.value = true
  try {
    const payload: { query: string; as_of?: string; limit?: number } = { query: term }
    if (asOf.value.trim()) payload.as_of = asOf.value.trim()
    if (typeof limit.value === 'number' && Number.isFinite(limit.value)) payload.limit = limit.value
    result.value = await searchRetrieval(payload)
    ElMessage.success(`命中 ${result.value.hits.length} 条（已前置过滤越权文档）`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '检索失败')
  } finally {
    searching.value = false
  }
}

async function runReindex(): Promise<void> {
  reindexing.value = true
  try {
    const response = await reindexRetrieval()
    ElMessage.success(`已重建索引：${response.indexed} 条文档`)
    await loadStatus()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '重建索引失败')
  } finally {
    reindexing.value = false
  }
}

function score(value: number): string {
  return value.toFixed(3)
}

onMounted(loadStatus)
</script>

<template>
  <div class="retrieval-page uc-page">
    <header class="page-head">
      <div>
        <h1>混合检索</h1>
        <p>tenant + scope + 行策略前置过滤后才进入关键词 / 向量 / 重排融合，结果带分数解释</p>
      </div>
      <div class="actions">
        <el-button :loading="loading" @click="loadStatus">刷新状态</el-button>
        <el-button type="primary" :loading="reindexing" @click="runReindex">重建索引</el-button>
      </div>
    </header>

    <el-alert v-if="errorMessage" :title="errorMessage" type="error" :closable="false" />

    <el-card v-if="status" class="status-card">
      <div class="status-grid">
        <div>
          <div class="label">Embedding</div>
          <div class="value">{{ status.embedding.provider }} / {{ status.embedding.model }}</div>
          <el-tag :type="status.embedding.endpoint_configured ? 'success' : 'warning'">
            {{ status.embedding.endpoint_configured ? 'HTTP 端点已配置' : '离线基线（非语义模型）' }}
          </el-tag>
        </div>
        <div>
          <div class="label">Rerank</div>
          <div class="value">{{ status.rerank.provider }} / {{ status.rerank.model }}</div>
          <el-tag :type="status.rerank.endpoint_configured ? 'success' : 'warning'">
            {{ status.rerank.endpoint_configured ? 'HTTP 端点已配置' : '词面重排基线' }}
          </el-tag>
        </div>
        <div>
          <div class="label">融合权重</div>
          <div class="value">
            关键词 {{ status.hybrid.keyword_weight }} / 向量 {{ status.hybrid.vector_weight }} /
            重排 {{ status.hybrid.rerank_weight }}
          </div>
          <div class="hint">candidate_k={{ status.hybrid.candidate_k }}，top_k={{ status.hybrid.top_k }}</div>
        </div>
        <div>
          <div class="label">索引与事件</div>
          <div class="value">索引文档 {{ status.index.documents }} / 租户事件 {{ status.event_count }}</div>
          <div class="hint">配置版本 {{ status.config_version }} · 模型 {{ status.index.models.join(', ') || '—' }}</div>
        </div>
      </div>
      <el-alert :title="status.quality_note" type="info" :closable="false" class="note" />
    </el-card>

    <el-card class="search-card">
      <el-form label-width="72px" @submit.prevent="runSearch">
        <el-form-item label="检索词">
          <el-input v-model="query" clearable placeholder="例如：华东区订单金额" @keyup.enter="runSearch" />
        </el-form-item>
        <el-form-item label="as_of">
          <el-input v-model="asOf" clearable placeholder="可选，ISO8601，例如 2026-12-15T00:00:00Z" />
        </el-form-item>
        <el-form-item label="limit">
          <el-input-number v-model="limit" :min="1" :max="200" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="searching" @click="runSearch">检索</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <template v-if="result">
      <el-alert
        :title="`可见候选 ${result.counts.visible_candidates}，命中 ${result.counts.hits}，前置过滤越权 scope ${result.counts.denied_scope}，行策略 ${result.counts.denied_row}`"
        type="success"
        :closable="false"
        class="note"
      />
      <el-table :data="result.hits" size="small" class="result-table">
        <el-table-column prop="rank" label="#" width="56" />
        <el-table-column prop="doc_id" label="事件" min-width="220" />
        <el-table-column prop="source_type" label="类型" width="120" />
        <el-table-column label="对象" min-width="140">
          <template #default="{ row }">{{ row.entity_type }}:{{ row.entity_id }}</template>
        </el-table-column>
        <el-table-column label="总分" width="86">
          <template #default="{ row }">{{ score(row.score) }}</template>
        </el-table-column>
        <el-table-column label="关键词/向量/重排" width="200">
          <template #default="{ row }">
            {{ score(row.keyword_score) }} / {{ score(row.vector_score) }} / {{ score(row.rerank_score) }}
          </template>
        </el-table-column>
        <el-table-column label="标签" min-width="160">
          <template #default="{ row }">
            <el-tag v-for="tag in row.semantic_tags" :key="tag" size="small" class="tag">{{ tag }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </template>
  </div>
</template>

<style scoped>
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 16px;
}
.page-head h1 {
  margin: 0 0 6px;
  font-size: 22px;
}
.page-head p {
  margin: 0;
  color: #606266;
}
.actions {
  display: flex;
  gap: 8px;
}
.status-card,
.search-card {
  margin-bottom: 16px;
}
.status-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 16px;
}
.label {
  color: #909399;
  font-size: 12px;
  margin-bottom: 4px;
}
.value {
  font-weight: 600;
  margin-bottom: 6px;
}
.hint {
  color: #909399;
  font-size: 12px;
}
.note {
  margin: 12px 0;
}
.result-table {
  margin-top: 12px;
}
.tag {
  margin-right: 4px;
}
</style>
