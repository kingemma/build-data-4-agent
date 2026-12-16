<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import BiChart from '../components/BiChart.vue'
import {
  askBi,
  createBiDashboard,
  deleteBiDashboard,
  drillBi,
  getBiDashboards,
  getBiQueries,
  getBiQuery,
  getBiStatus,
  refreshBiDashboard,
  updateBiDashboard,
  type BiAskResultRow,
  type BiDashboardRow,
  type BiFilterRow,
  type BiQueryDetailRow,
  type BiQuerySummaryRow,
  type BiResultRow,
  type BiStatusRow,
  type BiWidgetResultRow,
} from '../api/client'

const activeTab = ref('ask')
const status = ref<BiStatusRow | null>(null)
const history = ref<BiQuerySummaryRow[]>([])
const dashboards = ref<BiDashboardRow[]>([])
const loading = ref(false)
const errorMessage = ref('')

const resultStack = ref<BiAskResultRow[]>([])
const currentResult = computed<BiAskResultRow | null>(
  () => resultStack.value[resultStack.value.length - 1] ?? null,
)
const selectedGroup = ref<Record<string, string> | null>(null)

const askForm = reactive({
  question: '各区域订单金额',
  dimensions: [] as string[],
  chart_type: 'auto',
  as_of: '2026-12-15T00:00:00Z',
  limit: undefined as number | undefined,
})

const drillForm = reactive({
  dimension: '',
})

const queryDetail = ref<BiQueryDetailRow | null>(null)
const detailVisible = ref(false)

const dashboardDialogVisible = ref(false)
const editingDashboardId = ref<string | null>(null)
const dashboardForm = reactive({
  name: '',
  description: '',
  widgetsText: '',
})
const refreshResult = ref<{
  dashboard: BiDashboardRow
  results: BiWidgetResultRow[]
} | null>(null)

const chartTypes = ['auto', 'table', 'bar', 'line', 'pie', 'kpi']

const dimensionLabels = computed(() => {
  const map: Record<string, string> = {}
  for (const item of status.value?.dimensions ?? []) {
    map[item.name] = item.display_name
  }
  return map
})

const resultColumns = computed(() => currentResult.value?.dimensions ?? [])

const selectedGroupLabel = computed(() => {
  if (!selectedGroup.value) return ''
  return Object.entries(selectedGroup.value)
    .map(([key, value]) => `${dimensionLabels.value[key] ?? key}=${value}`)
    .join('，')
})

function dimensionLabel(name: string): string {
  return dimensionLabels.value[name] ?? name
}

function formatValue(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

function rowLabel(row: BiResultRow): string {
  const dimensions = currentResult.value?.dimensions ?? []
  if (!dimensions.length) return formatValue(row.value)
  return dimensions.map((name) => `${dimensionLabel(name)}=${row.group[name] ?? 'null'}`).join(' / ')
}

function filterLabel(filters: BiFilterRow[]): string {
  return filters.map((item) => `${dimensionLabel(item.dimension)}=${item.value}`).join(', ')
}

function groupKey(row: BiResultRow): string {
  return JSON.stringify(row.group)
}

async function loadStatus(): Promise<void> {
  status.value = await getBiStatus()
}

async function loadHistory(): Promise<void> {
  const data = await getBiQueries(50)
  history.value = data.queries
}

async function loadDashboards(): Promise<void> {
  const data = await getBiDashboards()
  dashboards.value = data.dashboards
}

async function loadAll(): Promise<void> {
  loading.value = true
  errorMessage.value = ''
  try {
    await Promise.all([loadStatus(), loadHistory(), loadDashboards()])
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载 BI 数据失败'
  } finally {
    loading.value = false
  }
}

async function submitAsk(): Promise<void> {
  if (!askForm.question.trim()) {
    ElMessage.warning('请输入问题')
    return
  }
  loading.value = true
  errorMessage.value = ''
  try {
    const result = await askBi({
      question: askForm.question.trim(),
      dimensions: askForm.dimensions.length ? askForm.dimensions : undefined,
      chart_type: askForm.chart_type,
      as_of: askForm.as_of.trim() || undefined,
      limit: askForm.limit ?? undefined,
    })
    resultStack.value = [result]
    selectedGroup.value = null
    drillForm.dimension = result.available_dimensions[0] ?? ''
    await Promise.all([loadHistory(), loadStatus()])
    ElMessage.success(`问数完成: ${result.rows.length} 行结果`)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '问数失败'
    ElMessage.error(errorMessage.value)
  } finally {
    loading.value = false
  }
}

function clearResult(): void {
  resultStack.value = []
  selectedGroup.value = null
  drillForm.dimension = ''
}

function selectRow(row: BiResultRow): void {
  selectedGroup.value = { ...row.group }
  ElMessage.info(`已选择下钻条件: ${rowLabel(row)}`)
}

function clearSelectedRow(): void {
  selectedGroup.value = null
}

async function submitDrill(): Promise<void> {
  const current = currentResult.value
  if (!current) {
    ElMessage.warning('请先完成一次问数')
    return
  }
  if (!drillForm.dimension) {
    ElMessage.warning('请选择下钻维度')
    return
  }
  loading.value = true
  errorMessage.value = ''
  try {
    const result = await drillBi(current.query_id, {
      dimension: drillForm.dimension,
      row: selectedGroup.value ?? undefined,
      chart_type: 'auto',
    })
    resultStack.value = [...resultStack.value, result]
    selectedGroup.value = null
    drillForm.dimension = result.available_dimensions[0] ?? ''
    await Promise.all([loadHistory(), loadStatus()])
    ElMessage.success(`下钻完成: ${result.rows.length} 行结果`)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '下钻失败'
    ElMessage.error(errorMessage.value)
  } finally {
    loading.value = false
  }
}

function backToParent(): void {
  if (resultStack.value.length > 1) {
    resultStack.value = resultStack.value.slice(0, -1)
    selectedGroup.value = null
  }
}

async function openQueryDetail(queryId: string): Promise<void> {
  try {
    queryDetail.value = await getBiQuery(queryId)
    detailVisible.value = true
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '加载查询详情失败')
  }
}

function openDashboardDialog(dashboard?: BiDashboardRow): void {
  if (dashboard) {
    editingDashboardId.value = dashboard.dashboard_id
    dashboardForm.name = dashboard.name
    dashboardForm.description = dashboard.description
    dashboardForm.widgetsText = JSON.stringify(dashboard.widgets, null, 2)
  } else {
    editingDashboardId.value = null
    dashboardForm.name = '销售经营看板'
    dashboardForm.description = '订单金额与区域下钻'
    dashboardForm.widgetsText = JSON.stringify(
      [
        {
          widget_id: 'w-sales-amount',
          title: '各区域订单金额',
          question: '各区域订单金额',
          dimensions: ['region'],
          filters: [],
          as_of: '2026-12-15T00:00:00Z',
          chart_type: 'bar',
        },
        {
          widget_id: 'w-sales-count',
          title: '订单总量',
          question: '订单量',
          dimensions: [],
          filters: [],
          as_of: '2026-12-15T00:00:00Z',
          chart_type: 'kpi',
        },
      ],
      null,
      2,
    )
  }
  dashboardDialogVisible.value = true
}

async function saveDashboard(): Promise<void> {
  if (!dashboardForm.name.trim()) {
    ElMessage.warning('仪表盘名称必填')
    return
  }
  let widgets: Array<Record<string, unknown>>
  try {
    const parsed = JSON.parse(dashboardForm.widgetsText)
    if (!Array.isArray(parsed)) throw new Error('widgets 必须是 JSON 数组')
    widgets = parsed as Array<Record<string, unknown>>
  } catch (error) {
    ElMessage.error(`widgets JSON 无效: ${error instanceof Error ? error.message : '解析失败'}`)
    return
  }
  loading.value = true
  try {
    if (editingDashboardId.value) {
      await updateBiDashboard(editingDashboardId.value, {
        name: dashboardForm.name.trim(),
        description: dashboardForm.description,
        widgets,
      })
      ElMessage.success('仪表盘已更新')
    } else {
      await createBiDashboard({
        name: dashboardForm.name.trim(),
        description: dashboardForm.description,
        widgets,
      })
      ElMessage.success('仪表盘已创建')
    }
    dashboardDialogVisible.value = false
    await Promise.all([loadDashboards(), loadStatus()])
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存仪表盘失败')
  } finally {
    loading.value = false
  }
}

async function removeDashboard(dashboard: BiDashboardRow): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除仪表盘「${dashboard.name}」？`, '删除确认', {
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await deleteBiDashboard(dashboard.dashboard_id)
    if (refreshResult.value?.dashboard.dashboard_id === dashboard.dashboard_id) {
      refreshResult.value = null
    }
    ElMessage.success('仪表盘已删除')
    await Promise.all([loadDashboards(), loadStatus()])
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除仪表盘失败')
  }
}

async function refreshDashboard(dashboard: BiDashboardRow): Promise<void> {
  loading.value = true
  try {
    refreshResult.value = await refreshBiDashboard(dashboard.dashboard_id)
    ElMessage.success(`已刷新 ${refreshResult.value.results.length} 个图表`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '刷新仪表盘失败')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadAll()
})
</script>

<template>
  <div class="bi-page">
    <div class="bi-header">
      <h2>BI 问数与钻取</h2>
      <div v-if="status" class="status-tags">
        <el-tag type="info">租户 {{ status.tenant }}</el-tag>
        <el-tag>问数 {{ status.queries }}</el-tag>
        <el-tag>仪表盘 {{ status.dashboards }}</el-tag>
        <el-tag type="success">指标 {{ status.metrics.length }}</el-tag>
        <el-tag type="warning">维度 {{ status.dimensions.length }}</el-tag>
      </div>
    </div>

    <el-alert
      v-if="errorMessage"
      :title="errorMessage"
      type="error"
      show-icon
      class="bi-alert"
    />

    <el-tabs v-model="activeTab">
      <el-tab-pane label="问数分析" name="ask">
        <el-card class="section-card">
          <div class="ask-form">
            <el-input
              v-model="askForm.question"
              placeholder="输入业务问题，例如：各区域订单金额 / 订单量趋势"
              class="question-input"
            />
            <div class="ask-row">
              <el-select
                v-model="askForm.dimensions"
                multiple
                collapse-tags
                placeholder="分析维度（留空自动识别）"
                class="dimension-select"
              >
                <el-option
                  v-for="dimension in status?.dimensions ?? []"
                  :key="dimension.name"
                  :label="`${dimension.display_name} (${dimension.name})`"
                  :value="dimension.name"
                />
              </el-select>
              <el-select v-model="askForm.chart_type" class="chart-select" placeholder="图表类型">
                <el-option
                  v-for="item in chartTypes"
                  :key="item"
                  :label="`图表: ${item}`"
                  :value="item"
                />
              </el-select>
              <el-input v-model="askForm.as_of" placeholder="as_of (ISO8601)" class="asof-input" />
              <el-input-number
                v-model="askForm.limit"
                :min="1"
                :max="1000"
                placeholder="limit"
                class="limit-input"
              />
              <el-button type="primary" :loading="loading" @click="submitAsk">提问</el-button>
              <el-button @click="clearResult">清空结果</el-button>
            </div>
          </div>
        </el-card>

        <el-card v-if="currentResult" class="section-card result-card">
          <div class="result-head">
            <div>
              <strong>{{ currentResult.question }}</strong>
              <div class="result-meta">
                <el-tag size="small">查询 {{ currentResult.query_id }}</el-tag>
                <el-tag size="small" type="success">指标 {{ currentResult.plan.metric_urn }}</el-tag>
                <el-tag size="small" type="info">图表 {{ currentResult.chart_type }}</el-tag>
                <el-tag v-if="currentResult.plan.matched_view" size="small">
                  视图 {{ currentResult.plan.matched_view }}
                </el-tag>
                <el-tag size="small">provenance {{ currentResult.provenance_ids.length }}</el-tag>
                <el-tag v-if="currentResult.masked_columns.length" size="small" type="warning">
                  脱敏列 {{ currentResult.masked_columns.join(', ') }}
                </el-tag>
              </div>
            </div>
            <div class="result-actions">
              <el-button v-if="resultStack.length > 1" size="small" @click="backToParent">
                返回上级
              </el-button>
            </div>
          </div>

          <div class="plan-line">
            <span>维度: {{ currentResult.dimensions.length ? currentResult.dimensions.map(dimensionLabel).join('、') : '无' }}</span>
            <span>
              过滤:
              {{ currentResult.filters.length
                ? currentResult.filters.map((item) => `${dimensionLabel(item.dimension)}=${item.value}`).join('，')
                : '无' }}
            </span>
            <span v-if="currentResult.drill_dimension">
              下钻维度: {{ dimensionLabel(currentResult.drill_dimension) }}
            </span>
          </div>

          <div v-if="currentResult.chart_type === 'kpi' && !currentResult.dimensions.length" class="kpi-box">
            <div class="kpi-value">{{ formatValue(currentResult.rows[0]?.value) }}</div>
            <div class="kpi-label">{{ currentResult.plan.metric_urn }}</div>
          </div>
          <BiChart
            v-else-if="currentResult.chart_type !== 'table' && currentResult.chart_type !== 'kpi'"
            :rows="currentResult.rows"
            :dimensions="currentResult.dimensions"
            :chart-type="currentResult.chart_type"
            :height="320"
          />

          <el-table :data="currentResult.rows" border class="result-table" empty-text="无聚合结果">
            <el-table-column
              v-for="column in resultColumns"
              :key="column"
              :label="dimensionLabel(column)"
            >
              <template #default="{ row }">{{ row.group[column] ?? 'null' }}</template>
            </el-table-column>
            <el-table-column label="指标值" prop="value">
              <template #default="{ row }">{{ formatValue(row.value) }}</template>
            </el-table-column>
            <el-table-column label="事件数">
              <template #default="{ row }">{{ row.event_ids.length }}</template>
            </el-table-column>
            <el-table-column label="操作" width="120">
              <template #default="{ row }">
                <el-button size="small" link type="primary" @click="selectRow(row)">选为下钻行</el-button>
              </template>
            </el-table-column>
          </el-table>

          <div class="drill-bar">
            <span class="drill-title">钻取</span>
            <el-select
              v-model="drillForm.dimension"
              placeholder="选择下钻维度"
              class="dimension-select"
              :disabled="!currentResult.available_dimensions.length"
            >
              <el-option
                v-for="name in currentResult.available_dimensions"
                :key="name"
                :label="`${dimensionLabel(name)} (${name})`"
                :value="name"
              />
            </el-select>
            <el-tag v-if="selectedGroupLabel" closable @close="clearSelectedRow">
              行过滤: {{ selectedGroupLabel }}
            </el-tag>
            <el-button
              type="primary"
              :loading="loading"
              :disabled="!currentResult.available_dimensions.length"
              @click="submitDrill"
            >
              下钻
            </el-button>
          </div>

          <div v-if="currentResult.plan.explanation.length" class="explanation">
            <div class="explanation-title">可解释计划</div>
            <ul>
              <li v-for="(line, index) in currentResult.plan.explanation" :key="index">{{ line }}</li>
            </ul>
          </div>
        </el-card>
        <el-empty v-else description="输入业务问题开始问数" />
      </el-tab-pane>

      <el-tab-pane label="查询历史" name="history">
        <div class="toolbar">
          <el-button @click="loadHistory">刷新历史</el-button>
        </div>
        <el-table :data="history" border empty-text="暂无查询历史">
          <el-table-column label="查询 ID" prop="query_id" min-width="200" />
          <el-table-column label="问题" prop="question" min-width="180" />
          <el-table-column label="指标" prop="metric_urn" min-width="200" />
          <el-table-column label="维度" min-width="120">
            <template #default="{ row }">{{ row.dimensions.join(', ') || '—' }}</template>
          </el-table-column>
          <el-table-column label="过滤" min-width="140">
            <template #default="{ row }">
              <span v-if="row.filters.length">{{ filterLabel(row.filters) }}</span>
              <span v-else>—</span>
            </template>
          </el-table-column>
          <el-table-column label="图表" prop="chart_type" width="90" />
          <el-table-column label="行数" prop="row_count" width="80" />
          <el-table-column label="下钻" width="120">
            <template #default="{ row }">{{ row.drill_dimension || '—' }}</template>
          </el-table-column>
          <el-table-column label="操作" width="100">
            <template #default="{ row }">
              <el-button size="small" link type="primary" @click="openQueryDetail(row.query_id)">查看</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="仪表盘" name="dashboards">
        <div class="toolbar">
          <el-button type="primary" @click="openDashboardDialog()">新建仪表盘</el-button>
          <el-button @click="loadDashboards">刷新列表</el-button>
        </div>
        <el-table :data="dashboards" border empty-text="暂无仪表盘">
          <el-table-column label="仪表盘 ID" prop="dashboard_id" min-width="200" />
          <el-table-column label="名称" prop="name" min-width="160" />
          <el-table-column label="描述" prop="description" min-width="180" />
          <el-table-column label="图表数" width="90">
            <template #default="{ row }">{{ row.widgets.length }}</template>
          </el-table-column>
          <el-table-column label="版本" prop="revision" width="80" />
          <el-table-column label="操作" width="230">
            <template #default="{ row }">
              <el-button size="small" type="primary" link @click="refreshDashboard(row)">刷新数据</el-button>
              <el-button size="small" link @click="openDashboardDialog(row)">编辑</el-button>
              <el-button size="small" link type="danger" @click="removeDashboard(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div v-if="refreshResult" class="widget-grid">
          <el-card
            v-for="widget in refreshResult.results"
            :key="widget.widget_id"
            class="widget-card"
          >
            <div class="result-head">
              <strong>{{ widget.title }}</strong>
              <el-tag size="small" type="info">{{ widget.chart_type }}</el-tag>
            </div>
            <div class="result-meta">
              <el-tag size="small">provenance {{ widget.provenance_ids.length }}</el-tag>
              <el-tag v-if="widget.masked_columns.length" size="small" type="warning">
                脱敏 {{ widget.masked_columns.join(', ') }}
              </el-tag>
            </div>
            <div v-if="widget.chart_type === 'kpi' && !widget.plan.dimensions.length" class="kpi-box">
              <div class="kpi-value">{{ formatValue(widget.rows[0]?.value) }}</div>
              <div class="kpi-label">{{ widget.plan.metric_urn }}</div>
            </div>
            <BiChart
              v-else-if="widget.chart_type !== 'table' && widget.chart_type !== 'kpi'"
              :rows="widget.rows"
              :dimensions="widget.plan.dimensions"
              :chart-type="widget.chart_type"
              :height="240"
            />
            <el-table :data="widget.rows" border size="small">
              <el-table-column
                v-for="dimension in widget.plan.dimensions"
                :key="dimension"
                :label="dimensionLabel(dimension)"
              >
                <template #default="{ row }">{{ row.group[dimension] ?? 'null' }}</template>
              </el-table-column>
              <el-table-column label="指标值">
                <template #default="{ row }">{{ formatValue(row.value) }}</template>
              </el-table-column>
            </el-table>
          </el-card>
        </div>
      </el-tab-pane>

      <el-tab-pane label="指标与维度" name="catalog">
        <el-card class="section-card">
          <template #header>指标目录</template>
          <el-table :data="status?.metrics ?? []" border>
            <el-table-column label="指标 URN" prop="metric_urn" min-width="220" />
            <el-table-column label="名称" prop="display_name" min-width="140" />
            <el-table-column label="实体" prop="entity_type" width="110" />
            <el-table-column label="单位" prop="unit" width="100" />
          </el-table>
        </el-card>
        <el-card class="section-card">
          <template #header>维度目录</template>
          <el-table :data="status?.dimensions ?? []" border>
            <el-table-column label="维度" prop="name" width="140" />
            <el-table-column label="展示名" prop="display_name" min-width="120" />
            <el-table-column label="实体" prop="entity_type" width="100" />
            <el-table-column label="类型" prop="kind" width="110" />
            <el-table-column label="枚举值" min-width="180">
              <template #default="{ row }">{{ row.allowed_values.join(', ') || '—' }}</template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="detailVisible" title="查询详情" width="760px">
      <template v-if="queryDetail">
        <p><strong>问题：</strong>{{ queryDetail.question }}</p>
        <p>
          <el-tag size="small">查询 {{ queryDetail.query_id }}</el-tag>
          <el-tag size="small" type="info">图表 {{ queryDetail.chart_type }}</el-tag>
          <el-tag size="small">as_of {{ queryDetail.as_of }}</el-tag>
          <el-tag size="small">计划 {{ queryDetail.plan_id }}</el-tag>
        </p>
        <p><strong>血缘事件：</strong>{{ queryDetail.provenance_ids.join(', ') || '—' }}</p>
        <el-table :data="queryDetail.rows" border size="small">
          <el-table-column label="分组">
            <template #default="{ row }">{{ JSON.stringify(row.group) }}</template>
          </el-table-column>
          <el-table-column label="指标值">
            <template #default="{ row }">{{ formatValue(row.value) }}</template>
          </el-table-column>
          <el-table-column label="事件数">
            <template #default="{ row }">{{ row.event_ids.length }}</template>
          </el-table-column>
        </el-table>
      </template>
    </el-dialog>

    <el-dialog
      v-model="dashboardDialogVisible"
      :title="editingDashboardId ? '编辑仪表盘' : '新建仪表盘'"
      width="720px"
    >
      <el-form label-width="96px">
        <el-form-item label="名称">
          <el-input v-model="dashboardForm.name" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="dashboardForm.description" />
        </el-form-item>
        <el-form-item label="图表定义">
          <el-input
            v-model="dashboardForm.widgetsText"
            type="textarea"
            :rows="14"
            placeholder="widgets JSON 数组"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dashboardDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="loading" @click="saveDashboard">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.bi-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.bi-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.bi-header h2 {
  margin: 0;
}
.status-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.bi-alert {
  margin-bottom: 4px;
}
.section-card {
  margin-bottom: 16px;
}
.ask-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ask-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}
.question-input {
  max-width: 720px;
}
.dimension-select {
  width: 240px;
}
.chart-select {
  width: 150px;
}
.asof-input {
  width: 220px;
}
.limit-input {
  width: 130px;
}
.result-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.result-meta {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
}
.plan-line {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin: 12px 0;
  color: #606266;
  font-size: 13px;
}
.result-table {
  margin-top: 12px;
}
.kpi-box {
  padding: 24px;
  text-align: center;
  background: #f5f7fa;
  border-radius: 8px;
  margin: 12px 0;
}
.kpi-value {
  font-size: 36px;
  font-weight: 700;
  color: #409eff;
}
.kpi-label {
  color: #909399;
  margin-top: 6px;
}
.drill-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid #ebeef5;
}
.drill-title {
  font-weight: 600;
}
.explanation {
  margin-top: 14px;
  color: #606266;
  font-size: 13px;
}
.explanation-title {
  font-weight: 600;
  margin-bottom: 4px;
}
.explanation ul {
  margin: 0;
  padding-left: 18px;
}
.toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}
.widget-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
  gap: 16px;
  margin-top: 16px;
}
.widget-card {
  margin-bottom: 8px;
}
</style>
