<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getJson, type TraceRow } from '../api/client'

const traces = ref<TraceRow[]>([])
const isLoading = ref(false)
const errorMessage = ref('')
const toolFilter = ref('')
const detail = ref<TraceRow | null>(null)

const tools = computed(() => Array.from(new Set(traces.value.map((trace) => trace.tool))))
const filtered = computed(() =>
  toolFilter.value
    ? traces.value.filter((trace) => trace.tool === toolFilter.value)
    : traces.value,
)
const groups = computed(() => {
  const map = new Map<string, TraceRow[]>()
  for (const trace of filtered.value) {
    const day = trace.occurred_at.slice(0, 10)
    const bucket = map.get(day) ?? []
    bucket.push(trace)
    map.set(day, bucket)
  }
  return Array.from(map.entries()).map(([day, items]) => ({
    day,
    items: [...items].sort((a, b) => b.occurred_at.localeCompare(a.occurred_at)),
  }))
})

async function load(): Promise<void> {
  isLoading.value = true
  try {
    traces.value = await getJson<TraceRow[]>('/traces')
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载失败'
  } finally {
    isLoading.value = false
  }
}

function timeOf(value: string): string {
  return value.replace('T', ' ').slice(11, 19)
}

onMounted(load)
</script>

<template>
  <div class="traces-page uc-page">
    <header class="page-head">
      <div>
        <h1>审计与轨迹</h1>
        <p>按时间轴查看 Agent 调用、事实引用与注入检测结果</p>
      </div>
      <div class="actions">
        <el-select v-model="toolFilter" clearable placeholder="全部工具" class="filter">
          <el-option v-for="tool in tools" :key="tool" :label="tool" :value="tool" />
        </el-select>
        <el-button @click="load">刷新</el-button>
      </div>
    </header>

    <el-alert
      v-if="errorMessage"
      :title="errorMessage"
      type="error"
      show-icon
      class="error-alert"
    />

    <div v-loading="isLoading" class="timeline">
      <section v-for="group in groups" :key="group.day" class="day-group">
        <h2 class="day-label">{{ group.day }}</h2>
        <ol class="events">
          <li v-for="trace in group.items" :key="trace.trace_id" class="event">
            <span class="dot" />
            <div class="card">
              <div class="card-head">
                <code class="tool">{{ trace.tool }}</code>
                <span class="time">{{ timeOf(trace.occurred_at) }}</span>
                <span class="subject">{{ trace.subject }}</span>
                <el-tag v-if="trace.injection_reasons.length" size="small" type="warning">
                  {{ trace.injection_reasons.length }} 项注入告警
                </el-tag>
              </div>
              <div class="card-body">
                <span>事实引用 {{ trace.fact_ids.length }}</span>
                <span>评分 {{ trace.outcome_score ?? '—' }}</span>
                <span class="followup">{{ trace.followup_behavior || '无后续行为' }}</span>
              </div>
              <el-button link type="primary" class="detail-btn" @click="detail = trace">
                查看详情 →
              </el-button>
            </div>
          </li>
        </ol>
      </section>
      <el-empty v-if="!isLoading && !groups.length" description="暂无轨迹数据" />
    </div>

    <el-drawer v-model="detail" title="轨迹详情" size="480px">
      <template v-if="detail">
        <dl class="detail-list">
          <div><dt>Trace ID</dt><dd class="mono">{{ detail.trace_id }}</dd></div>
          <div><dt>时间</dt><dd>{{ detail.occurred_at }}</dd></div>
          <div><dt>身份</dt><dd>{{ detail.subject }}</dd></div>
          <div><dt>租户</dt><dd>{{ detail.tenant }}</dd></div>
          <div><dt>工具</dt><dd class="mono">{{ detail.tool }}</dd></div>
          <div><dt>后续行为</dt><dd>{{ detail.followup_behavior || '—' }}</dd></div>
          <div><dt>评分</dt><dd>{{ detail.outcome_score ?? '—' }}</dd></div>
        </dl>
        <p class="label">参数</p>
        <pre class="json">{{ JSON.stringify(detail.params, null, 2) }}</pre>
        <p class="label">事实引用</p>
        <pre class="json">{{ detail.fact_ids.join('\n') || '—' }}</pre>
        <p v-if="detail.injection_reasons.length" class="label">注入告警</p>
        <pre v-if="detail.injection_reasons.length" class="json">
{{ detail.injection_reasons.join('\n') }}</pre>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.page-head {
  display: flex; align-items: flex-end; justify-content: space-between;
  border-bottom: 1px solid var(--uc-line); padding-bottom: 18px; margin-bottom: 20px;
}
h1 { margin: 0; font-size: 26px; }
p { margin: 6px 0 0; color: var(--uc-muted); font-size: 13px; }
.actions { display: flex; gap: 10px; }
.filter { width: 180px; }
.error-alert { margin-bottom: 16px; }
.timeline { position: relative; padding-left: 8px; }
.day-group { margin-bottom: 26px; }
.day-label {
  margin: 0 0 12px; font-family: var(--uc-mono); font-size: 12px;
  color: var(--uc-amber); letter-spacing: 0.1em;
}
.events { list-style: none; margin: 0; padding: 0 0 0 22px; border-left: 1px solid var(--uc-line); }
.event { position: relative; margin-bottom: 12px; }
.dot {
  position: absolute; left: -28px; top: 16px; width: 9px; height: 9px;
  background: var(--uc-cyan); border-radius: 50%; box-shadow: 0 0 8px var(--uc-cyan);
}
.card {
  padding: 12px 16px; background: var(--uc-panel);
  border: 1px solid var(--uc-line);
}
.card-head { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.tool { font-family: var(--uc-mono); color: var(--uc-cyan); font-size: 12px; }
.time { font-family: var(--uc-mono); color: var(--uc-amber); font-size: 11px; }
.subject { color: var(--uc-muted); font-size: 12px; }
.card-body {
  display: flex; gap: 18px; margin-top: 8px; color: var(--uc-muted); font-size: 12px;
}
.followup { margin-left: auto; }
.detail-btn { margin-top: 6px; padding: 0; }
.detail-list {
  display: grid; grid-template-columns: 1fr; gap: 10px; margin: 0 0 20px;
}
.detail-list dt { color: var(--uc-muted); font-size: 11px; }
.detail-list dd { margin: 4px 0 0; font-size: 13px; word-break: break-all; }
.mono { font-family: var(--uc-mono); }
.label {
  margin: 16px 0 8px; font-family: var(--uc-mono);
  font-size: 10px; letter-spacing: 0.1em; color: var(--uc-amber);
}
.json {
  margin: 0; padding: 12px; max-height: 260px; overflow: auto;
  background: var(--uc-ink); border: 1px solid var(--uc-line);
  font-family: var(--uc-mono); font-size: 11px; white-space: pre-wrap;
}
</style>
