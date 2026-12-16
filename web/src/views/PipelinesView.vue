<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  createConnector, createPipeline, createPipelineBundle, deleteConnector,
  deletePipeline, getConnectors, getDagRuns, getPipelineBundles,
  getPipelineRuns, getPipelines, getPipelineSchedulerStatus,
  getPipelineStatus, getPipelineTable, getPipelineTables,
  runPipeline, runPipelineDag, testConnector, tickPipelineScheduler,
  updateConnector, updatePipeline, verifyPipelineBundle,
  type BundleRow, type ConnectorRow, type DagRunRow, type PipelineRow,
  type PipelineRunRow, type ScheduleStatusRow, type TableInfoRow,
} from '../api/client'

const activeTab = ref('pipelines')
const loading = ref(false)
const errorMessage = ref('')
const pipelines = ref<PipelineRow[]>([])
const connectors = ref<ConnectorRow[]>([])
const runs = ref<PipelineRunRow[]>([])
const dagRuns = ref<DagRunRow[]>([])
const tables = ref<TableInfoRow[]>([])
const schedules = ref<ScheduleStatusRow[]>([])
const bundles = ref<BundleRow[]>([])
const statusSummary = ref<Record<string, unknown>>({})
const selectedRun = ref<PipelineRunRow | null>(null)
const tableRows = ref<Record<string, unknown>[]>([])
const tableTitle = ref('')
const tableColumns = computed(() => {
  if (!tableRows.value.length) return []
  return Object.keys(tableRows.value[0])
})
const dagTargets = ref('')
const schedulerNow = ref('')
const busy = ref(false)
const connectorTest = ref<Record<string, unknown> | null>(null)
const verifyResult = ref<Record<string, unknown> | null>(null)

const pipelineDialogOpen = ref(false)
const pipelineDialogMode = ref<'create' | 'edit'>('create')
const pipelineEditingId = ref('')
const pipelineSpec = ref('')

const connectorDialogOpen = ref(false)
const connectorDialogMode = ref<'create' | 'edit'>('create')
const connectorEditingId = ref('')
const connectorSpec = ref('')

const bundleDialogOpen = ref(false)
const bundleLabel = ref('')
const bundleVersion = ref('1.0.0')

const pipelineTemplate = {
  pipeline_id: 'pipeline-demo',
  name: '示例管线',
  description: '',
  enabled: true,
  source_connector: 'connector-orders-volume',
  schedule: null,
  depends_on: [],
  layers: [
    {
      layer_id: 'ods_orders',
      layer: 'ods',
      operations: [],
      expectations: [
        { expectation_id: 'ods-row-count', type: 'row_count', params: { min: 1 }, severity: 'fail' },
      ],
    },
    {
      layer_id: 'ads_orders',
      layer: 'ads',
      source_layer: 'ods_orders',
      operations: [{ op: 'select', fields: ['order_id', 'region', 'amount'] }],
      expectations: [],
    },
  ],
}

const connectorTemplate = {
  connector_id: 'connector-demo',
  name: '示例连接器',
  description: '',
  type: 'volume',
  source_type: 'business_system',
  config: { volume: 'sales/business/orders', path: 'orders.jsonl' },
  tags: [],
}

function parseJsonSpec(text: string, label: string): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(text)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      ElMessage.error(`${label} 必须是 JSON 对象`)
      return null
    }
    return parsed as Record<string, unknown>
  } catch (error) {
    ElMessage.error(`${label} JSON 解析失败: ${error instanceof Error ? error.message : '未知错误'}`)
    return null
  }
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const [pipelineRes, connectorRes, runRes, dagRes, tableRes, scheduleRes, bundleRes, statusRes] = await Promise.all([
      getPipelines(), getConnectors(), getPipelineRuns(), getDagRuns(),
      getPipelineTables(), getPipelineSchedulerStatus(), getPipelineBundles(), getPipelineStatus(),
    ])
    pipelines.value = pipelineRes.pipelines
    connectors.value = connectorRes.connectors
    runs.value = runRes
    dagRuns.value = dagRes
    tables.value = tableRes
    schedules.value = scheduleRes.schedules
    bundles.value = bundleRes
    statusSummary.value = statusRes
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载管线数据失败'
  } finally {
    loading.value = false
  }
}

function openCreatePipeline(): void {
  pipelineDialogMode.value = 'create'
  pipelineEditingId.value = ''
  pipelineSpec.value = JSON.stringify(pipelineTemplate, null, 2)
  pipelineDialogOpen.value = true
}

function openEditPipeline(pipeline: PipelineRow): void {
  pipelineDialogMode.value = 'edit'
  pipelineEditingId.value = pipeline.pipeline_id
  const { version: _version, created_at: _created, updated_at: _updated, created_by: _by, ...editable } = pipeline
  pipelineSpec.value = JSON.stringify(editable, null, 2)
  pipelineDialogOpen.value = true
}

async function submitPipeline(): Promise<void> {
  const payload = parseJsonSpec(pipelineSpec.value, '管线定义')
  if (!payload) return
  busy.value = true
  try {
    if (pipelineDialogMode.value === 'edit' && pipelineEditingId.value) {
      await updatePipeline(pipelineEditingId.value, payload)
      ElMessage.success('管线已更新（版本号自动递增）')
    } else {
      await createPipeline(payload)
      ElMessage.success('管线已创建')
    }
    pipelineDialogOpen.value = false
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存管线失败')
  } finally {
    busy.value = false
  }
}

async function removePipeline(pipelineId: string): Promise<void> {
  try {
    await deletePipeline(pipelineId)
    ElMessage.success('管线已删除')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除管线失败')
  }
}

async function executePipeline(pipeline: PipelineRow): Promise<void> {
  busy.value = true
  try {
    const run = await runPipeline(pipeline.pipeline_id)
    selectedRun.value = run
    if (run.status === 'succeeded') ElMessage.success(`管线 ${pipeline.pipeline_id} 运行成功`)
    else ElMessage.warning(`管线 ${pipeline.pipeline_id} 运行${run.status === 'failed' ? '失败' : run.status}`)
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '运行管线失败')
  } finally {
    busy.value = false
  }
}

async function executeDag(): Promise<void> {
  busy.value = true
  try {
    const ids = dagTargets.value.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
    const dag = await runPipelineDag(ids.length ? { pipeline_ids: ids } : {})
    if (dag.status === 'succeeded') ElMessage.success(`DAG ${dag.dag_run_id} 执行成功`)
    else ElMessage.warning(`DAG ${dag.dag_run_id} 状态: ${dag.status}`)
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '执行 DAG 失败')
  } finally {
    busy.value = false
  }
}

function openCreateConnector(): void {
  connectorDialogMode.value = 'create'
  connectorEditingId.value = ''
  connectorSpec.value = JSON.stringify(connectorTemplate, null, 2)
  connectorDialogOpen.value = true
}

function openEditConnector(connector: ConnectorRow): void {
  connectorDialogMode.value = 'edit'
  connectorEditingId.value = connector.connector_id
  const { revision: _rev, created_at: _created, updated_at: _updated, created_by: _by, ...editable } = connector
  connectorSpec.value = JSON.stringify(editable, null, 2)
  connectorDialogOpen.value = true
}

async function submitConnector(): Promise<void> {
  const payload = parseJsonSpec(connectorSpec.value, '连接器定义')
  if (!payload) return
  busy.value = true
  try {
    if (connectorDialogMode.value === 'edit' && connectorEditingId.value) {
      await updateConnector(connectorEditingId.value, payload)
      ElMessage.success('连接器已更新')
    } else {
      await createConnector(payload)
      ElMessage.success('连接器已创建')
    }
    connectorDialogOpen.value = false
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存连接器失败')
  } finally {
    busy.value = false
  }
}

async function removeConnector(connectorId: string): Promise<void> {
  try {
    await deleteConnector(connectorId)
    ElMessage.success('连接器已删除')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除连接器失败')
  }
}

async function runConnectorTest(connectorId: string): Promise<void> {
  try {
    connectorTest.value = await testConnector(connectorId)
    ElMessage.success(`连接器可用，读取 ${(connectorTest.value.record_count as number)} 条记录`)
  } catch (error) {
    connectorTest.value = null
    ElMessage.error(error instanceof Error ? error.message : '连接器测试失败')
  }
}

async function previewTable(table: TableInfoRow): Promise<void> {
  try {
    const result = await getPipelineTable(table.pipeline_id, table.layer_id)
    tableRows.value = result.rows
    tableTitle.value = `${table.pipeline_id} / ${table.layer_id}（${result.table.row_count} 行，版本 v${result.table.pipeline_version}，run ${result.table.run_id}）`
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '读取物化表失败')
  }
}

function inspectRun(run: PipelineRunRow): void {
  selectedRun.value = run
}

async function tickScheduler(): Promise<void> {
  busy.value = true
  try {
    const now = schedulerNow.value.trim()
    if (now && Number.isNaN(Date.parse(now))) {
      ElMessage.warning('now 必须为 ISO8601 时间')
      return
    }
    const result = await tickPipelineScheduler(now || undefined)
    if (result.due.length === 0) ElMessage.info('当前时间没有到期的调度')
    else ElMessage.success(`触发 ${result.due.length} 条管线，DAG 状态 ${result.dag_run?.status ?? 'idle'}`)
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '调度触发失败')
  } finally {
    busy.value = false
  }
}

async function createBundle(): Promise<void> {
  busy.value = true
  try {
    const bundle = await createPipelineBundle({ label: bundleLabel.value.trim(), version: bundleVersion.value.trim() || '1.0.0' })
    bundleDialogOpen.value = false
    ElMessage.success(`Bundle ${bundle.bundle_id} 已导出`)
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '导出 Bundle 失败')
  } finally {
    busy.value = false
  }
}

async function verifyBundle(bundleId: string): Promise<void> {
  try {
    verifyResult.value = await verifyPipelineBundle(bundleId)
    if (verifyResult.value.valid) ElMessage.success('Bundle 校验通过')
    else ElMessage.warning('Bundle 校验失败')
  } catch (error) {
    verifyResult.value = null
    ElMessage.error(error instanceof Error ? error.message : '校验 Bundle 失败')
  }
}

function formatJson(value: unknown): string {
  return JSON.stringify(value, null, 2)
}

onMounted(load)
</script>

<template>
  <el-card>
    <template #header>
      <div class="header-row">
        <span>声明式数据管线</span>
        <div>
          <el-button size="small" :loading="loading" @click="load">刷新</el-button>
          <el-button size="small" type="primary" @click="openCreatePipeline">新建管线</el-button>
          <el-button size="small" @click="openCreateConnector">新建连接器</el-button>
        </div>
      </div>
    </template>

    <el-alert v-if="errorMessage" :title="errorMessage" type="error" :closable="false" show-icon />
    <div class="summary-line">
      <el-tag>管线 {{ (statusSummary.pipelines as number) ?? pipelines.length }}</el-tag>
      <el-tag>连接器 {{ (statusSummary.connectors as number) ?? connectors.length }}</el-tag>
      <el-tag>物化表 {{ (statusSummary.tables as number) ?? tables.length }}</el-tag>
      <el-tag>运行 {{ (statusSummary.runs as number) ?? runs.length }}</el-tag>
      <el-tag>DAG 运行 {{ (statusSummary.dag_runs as number) ?? dagRuns.length }}</el-tag>
      <el-tag>Bundle {{ (statusSummary.bundles as number) ?? bundles.length }}</el-tag>
    </div>

    <el-tabs v-model="activeTab">
      <el-tab-pane label="管线与运行" name="pipelines">
        <el-table :data="pipelines" size="small" style="width: 100%">
          <el-table-column prop="pipeline_id" label="管线 ID" min-width="170" />
          <el-table-column prop="name" label="名称" min-width="150" />
          <el-table-column prop="version" label="版本" width="70" />
          <el-table-column prop="source_connector" label="源连接器" min-width="170" />
          <el-table-column label="分层" min-width="190">
            <template #default="{ row }">
              <el-tag v-for="layer in (row as PipelineRow).layers" :key="layer.layer_id" size="small" class="tag-gap">
                {{ layer.layer }}:{{ layer.layer_id }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="依赖" min-width="140">
            <template #default="{ row }">
              <span v-if="!(row as PipelineRow).depends_on.length">-</span>
              <el-tag v-for="dep in (row as PipelineRow).depends_on" :key="dep" size="small" class="tag-gap">{{ dep }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag :type="(row as PipelineRow).enabled ? 'success' : 'info'" size="small">
                {{ (row as PipelineRow).enabled ? '启用' : '禁用' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="230">
            <template #default="{ row }">
              <el-button size="small" type="primary" :loading="busy" @click="executePipeline(row as PipelineRow)">运行</el-button>
              <el-button size="small" @click="openEditPipeline(row as PipelineRow)">编辑</el-button>
              <el-button size="small" type="danger" @click="removePipeline((row as PipelineRow).pipeline_id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="section-title">DAG 批量执行</div>
        <div class="inline-controls">
          <el-input v-model="dagTargets" placeholder="指定管线 ID（逗号分隔，留空为全部启用管线）" style="max-width: 420px" />
          <el-button type="primary" :loading="busy" @click="executeDag">执行 DAG</el-button>
        </div>

        <div class="section-title">运行历史</div>
        <el-table :data="runs" size="small" style="width: 100%" @row-click="inspectRun">
          <el-table-column prop="run_id" label="运行 ID" min-width="180" />
          <el-table-column prop="pipeline_id" label="管线" min-width="170" />
          <el-table-column prop="pipeline_version" label="版本" width="70" />
          <el-table-column prop="status" label="状态" width="100" />
          <el-table-column prop="trigger" label="触发" width="90" />
          <el-table-column prop="logical_date" label="业务日期" min-width="170" />
          <el-table-column label="物化表" min-width="200">
            <template #default="{ row }">
              <span v-for="(count, layer) in (row as PipelineRunRow).tables" :key="layer" class="tag-gap">{{ layer }}:{{ count }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="error" label="错误" min-width="180" />
        </el-table>

        <div v-if="selectedRun" class="detail-panel">
          <div class="section-title">运行详情 {{ selectedRun.run_id }}</div>
          <div>状态: <el-tag size="small">{{ selectedRun.status }}</el-tag> 触发: {{ selectedRun.trigger }} 业务日期: {{ selectedRun.logical_date ?? '-' }}</div>
          <div v-if="selectedRun.error" class="error-text">错误: {{ selectedRun.error }}</div>
          <div v-if="selectedRun.warnings.length">告警: {{ selectedRun.warnings.join('；') }}</div>
          <el-table :data="selectedRun.expectations" size="small" style="width: 100%; margin-top: 8px">
            <el-table-column prop="layer_id" label="层" width="140" />
            <el-table-column prop="expectation_id" label="Expectation" min-width="170" />
            <el-table-column prop="type" label="类型" width="120" />
            <el-table-column prop="severity" label="级别" width="70" />
            <el-table-column prop="status" label="结果" width="80" />
            <el-table-column prop="message" label="说明" min-width="220" />
          </el-table>
        </div>

        <div class="section-title">DAG 运行历史</div>
        <el-table :data="dagRuns" size="small" style="width: 100%">
          <el-table-column prop="dag_run_id" label="DAG 运行 ID" min-width="180" />
          <el-table-column prop="status" label="状态" width="100" />
          <el-table-column prop="trigger" label="触发" width="90" />
          <el-table-column prop="logical_date" label="业务日期" min-width="170" />
          <el-table-column label="步骤" min-width="280">
            <template #default="{ row }">
              <span v-for="step in (row as DagRunRow).steps" :key="step.pipeline_id" class="tag-gap">
                {{ step.pipeline_id }}:{{ step.status }}<template v-if="step.blocked_by.length">(被 {{ step.blocked_by.join(',') }} 阻塞)</template>
              </span>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="物化表" name="tables">
        <el-table :data="tables" size="small" style="width: 100%">
          <el-table-column prop="pipeline_id" label="管线" min-width="180" />
          <el-table-column prop="layer_id" label="层" min-width="150" />
          <el-table-column prop="layer" label="层级" width="90" />
          <el-table-column prop="pipeline_version" label="版本" width="70" />
          <el-table-column prop="row_count" label="行数" width="80" />
          <el-table-column prop="run_id" label="来源运行" min-width="180" />
          <el-table-column prop="updated_at" label="更新时间" min-width="180" />
          <el-table-column label="操作" width="100">
            <template #default="{ row }">
              <el-button size="small" @click="previewTable(row as TableInfoRow)">预览</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="tableTitle" class="detail-panel">
          <div class="section-title">{{ tableTitle }}</div>
          <el-table v-if="tableRows.length" :data="tableRows" size="small" style="width: 100%">
            <el-table-column v-for="column in tableColumns" :key="column" :prop="column" :label="column" min-width="130" />
          </el-table>
          <el-empty v-else description="表中没有数据" />
        </div>
      </el-tab-pane>

      <el-tab-pane label="连接器" name="connectors">
        <el-table :data="connectors" size="small" style="width: 100%">
          <el-table-column prop="connector_id" label="连接器 ID" min-width="180" />
          <el-table-column prop="name" label="名称" min-width="150" />
          <el-table-column prop="type" label="类型" width="90" />
          <el-table-column prop="source_type" label="源类型" width="130" />
          <el-table-column prop="revision" label="修订" width="70" />
          <el-table-column label="配置" min-width="220">
            <template #default="{ row }">
              <code>{{ JSON.stringify((row as ConnectorRow).config) }}</code>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="240">
            <template #default="{ row }">
              <el-button size="small" type="primary" @click="runConnectorTest((row as ConnectorRow).connector_id)">测试</el-button>
              <el-button size="small" @click="openEditConnector(row as ConnectorRow)">编辑</el-button>
              <el-button size="small" type="danger" @click="removeConnector((row as ConnectorRow).connector_id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-alert
          v-if="connectorTest"
          class="test-result"
          type="success"
          :closable="false"
          :title="`连接器测试: ${connectorTest.connector_id} 读取 ${connectorTest.record_count} 条，字段 ${(connectorTest.fields as string[]).join(', ')}`"
        />
      </el-tab-pane>

      <el-tab-pane label="调度与 Bundle" name="scheduler">
        <div class="section-title">调度状态</div>
        <div class="inline-controls">
          <el-input v-model="schedulerNow" placeholder="模拟当前时间（ISO8601，可选）" style="max-width: 320px" />
          <el-button type="primary" :loading="busy" @click="tickScheduler">调度 Tick</el-button>
        </div>
        <el-table :data="schedules" size="small" style="width: 100%">
          <el-table-column prop="pipeline_id" label="管线" min-width="180" />
          <el-table-column prop="cron" label="Cron" width="150" />
          <el-table-column prop="timezone" label="时区" width="90" />
          <el-table-column label="启用" width="80">
            <template #default="{ row }">
              <el-tag :type="(row as ScheduleStatusRow).enabled ? 'success' : 'info'" size="small">
                {{ (row as ScheduleStatusRow).enabled ? '启用' : '禁用' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="next_run_at" label="下次触发" min-width="190" />
          <el-table-column prop="last_slot" label="上次触发槽位" min-width="190" />
        </el-table>

        <div class="section-title">CI/CD Bundle</div>
        <div class="inline-controls">
          <el-button type="primary" @click="bundleDialogOpen = true">导出 Bundle</el-button>
        </div>
        <el-table :data="bundles" size="small" style="width: 100%">
          <el-table-column prop="bundle_id" label="Bundle ID" min-width="190" />
          <el-table-column prop="label" label="标签" width="130" />
          <el-table-column prop="version" label="版本" width="90" />
          <el-table-column prop="created_by" label="创建人" width="100" />
          <el-table-column label="校验和" min-width="220">
            <template #default="{ row }">
              <code>{{ (row as BundleRow).manifest.checksum.slice(0, 16) }}…</code>
              <span class="tag-gap">管道 {{ (row as BundleRow).manifest.artifact_counts.pipelines }} / 连接器 {{ (row as BundleRow).manifest.artifact_counts.connectors }} / 规则 {{ (row as BundleRow).manifest.artifact_counts.quality_rules }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="created_at" label="创建时间" min-width="180" />
          <el-table-column label="操作" width="110">
            <template #default="{ row }">
              <el-button size="small" type="primary" @click="verifyBundle((row as BundleRow).bundle_id)">校验</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-alert
          v-if="verifyResult"
          class="test-result"
          :type="verifyResult.valid ? 'success' : 'error'"
          :closable="false"
          :title="`Bundle ${verifyResult.bundle_id} 校验${verifyResult.valid ? '通过' : '失败'}，checksum ${verifyResult.actual_checksum}`"
          :description="(verifyResult.issues as string[]).join('；')"
        />
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="pipelineDialogOpen" :title="pipelineDialogMode === 'edit' ? '编辑管线' : '新建管线'" width="760px">
      <el-alert type="info" :closable="false" title="以 JSON 声明管线（ODS/DWD/DWS/DIM/ADS 分层、operations、expectations、schedule、depends_on）。保存时版本号自动递增。" />
      <el-input v-model="pipelineSpec" type="textarea" :rows="22" class="spec-input" />
      <template #footer>
        <el-button @click="pipelineDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitPipeline">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="connectorDialogOpen" :title="connectorDialogMode === 'edit' ? '编辑连接器' : '新建连接器'" width="640px">
      <el-alert type="info" :closable="false" title="连接器配置禁止直接存放机密；HTTP 令牌使用 token_env 指定环境变量名。" />
      <el-input v-model="connectorSpec" type="textarea" :rows="16" class="spec-input" />
      <template #footer>
        <el-button @click="connectorDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitConnector">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="bundleDialogOpen" title="导出 CI/CD Bundle" width="480px">
      <el-form label-width="80px">
        <el-form-item label="标签">
          <el-input v-model="bundleLabel" placeholder="如 release-2026-12" />
        </el-form-item>
        <el-form-item label="版本">
          <el-input v-model="bundleVersion" placeholder="1.0.0" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="bundleDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="createBundle">导出</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<style scoped>
.header-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.summary-line {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.section-title {
  margin: 16px 0 8px;
  font-weight: 600;
}
.inline-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
  align-items: center;
}
.tag-gap {
  margin-right: 6px;
}
.detail-panel {
  margin-top: 14px;
  padding: 12px;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #fafafa;
}
.error-text {
  color: #f56c6c;
  margin-top: 6px;
}
.test-result {
  margin-top: 12px;
}
.spec-input {
  margin-top: 10px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
</style>
