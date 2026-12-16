<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  acceptQualitySuggestion, analyzeQualityAgent, computeQualityDrift,
  createQualityProfile, createQualityRule, deleteQualityRule, diagnoseQualityAgent,
  getQualityAlerts, getQualityBlocks, getQualityProfiles, getQualityRules,
  getQualityRuns, getQualityStatus, getQualitySuggestions, rejectQualitySuggestion,
  runQualityRules, updateQualityAlert, updateQualityRule,
  type QualityAgentAnalysis, type QualityAlertRow, type QualityBlockRow,
  type QualityDiagnosis, type QualityDriftResultRow, type QualityProfileRow,
  type QualityRuleRow, type QualityRulesDocument, type QualityRunRow,
  type QualityStatus, type QualitySuggestionRow,
} from '../api/client'

const activeTab = ref('rules')
const status = ref<QualityStatus | null>(null)
const rulesDocument = ref<QualityRulesDocument | null>(null)
const runs = ref<QualityRunRow[]>([])
const latestRun = ref<QualityRunRow | null>(null)
const profiles = ref<QualityProfileRow[]>([])
const selectedProfileId = ref('')
const driftResults = ref<QualityDriftResultRow[]>([])
const alerts = ref<QualityAlertRow[]>([])
const blocks = ref<QualityBlockRow[]>([])
const suggestions = ref<QualitySuggestionRow[]>([])
const analysis = ref<QualityAgentAnalysis | null>(null)
const diagnosis = ref<QualityDiagnosis | null>(null)
const loading = ref(false)
const errorMessage = ref('')

const ruleDialogVisible = ref(false)
const editingRuleId = ref<string | null>(null)
const ruleForm = reactive({
  rule_id: '',
  name: '',
  description: '',
  type: 'completeness',
  severity: 'warning',
  blocking: 'false',
  enabled: 'true',
  source_id: '',
  entity_type: '',
  asset_ref: '',
  field: '',
  min_ratio: 1,
  max_age_minutes: 1440,
  fields: '',
  max_duplicate_ratio: 0,
  allowed_values: '',
  min_value: undefined as number | undefined,
  max_value: undefined as number | undefined,
  pattern: '',
  left_field: '',
  operator: 'eq',
  right_field: '',
  right_value: '',
  when_field: '',
  when_value: '',
  max_invalid_ratio: 0,
})

const profileForm = reactive({
  source_id: '',
  entity_type: '',
  asset_ref: '',
  as_of: '',
})
const selectedProfile = ref<QualityProfileRow | null>(null)
const driftForm = reactive({
  baseline_profile_id: '',
  current_profile_id: '',
  field: '',
  methods: ['ks', 'psi', 'wasserstein', 'chi_square', 'js'] as string[],
})

const alertDialogVisible = ref(false)
const alertActionForm = reactive({
  alert_id: '',
  action: 'ack' as 'ack' | 'resolve' | 'reopen',
  note: '',
})

const agentForm = reactive({
  source_id: '',
  entity_type: '',
  asset_ref: '',
})
const diagnoseForm = reactive({
  alert_id: '',
  run_id: '',
})

const ruleTypes = ['completeness', 'freshness', 'uniqueness', 'validity', 'consistency']
const driftMethods = ['ks', 'psi', 'wasserstein', 'chi_square', 'js']
const severities = ['info', 'warning', 'critical']
const operators = ['eq', 'neq', 'gt', 'gte', 'lt', 'lte']

const openAlerts = computed(() => alerts.value.filter((item) => item.status !== 'resolved'))

function targetLabel(target: { source_id?: string | null; entity_type?: string | null; asset_ref?: string | null }): string {
  const parts: string[] = []
  if (target.source_id) parts.push(`source=${target.source_id}`)
  if (target.entity_type) parts.push(`entity=${target.entity_type}`)
  if (target.asset_ref) parts.push(`asset=${target.asset_ref}`)
  return parts.length ? parts.join(' / ') : '*'
}

function formatNumber(value: number | null | undefined, digits = 4): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return Number(value).toFixed(digits)
}

async function loadAll(): Promise<void> {
  loading.value = true
  try {
    const [statusData, rulesData, runsData, profilesData, alertsData, blocksData, suggestionsData] =
      await Promise.all([
        getQualityStatus(),
        getQualityRules(),
        getQualityRuns(),
        getQualityProfiles(),
        getQualityAlerts(),
        getQualityBlocks(),
        getQualitySuggestions(),
      ])
    status.value = statusData
    rulesDocument.value = rulesData
    runs.value = runsData
    profiles.value = profilesData
    alerts.value = alertsData
    blocks.value = blocksData
    suggestions.value = suggestionsData
    if (profilesData.length && !driftForm.baseline_profile_id) {
      driftForm.baseline_profile_id = profilesData[profilesData.length - 1].profile_id
    }
    if (profilesData.length && !driftForm.current_profile_id) {
      driftForm.current_profile_id = profilesData[0].profile_id
    }
    if (!selectedProfileId.value && profilesData.length) {
      selectedProfileId.value = profilesData[0].profile_id
      selectedProfile.value = profilesData[0]
    }
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载质量数据失败'
  } finally {
    loading.value = false
  }
}

function parseLiteral(raw: string): unknown {
  const text = raw.trim()
  if (text === 'true') return true
  if (text === 'false') return false
  if (text !== '' && !Number.isNaN(Number(text)) && /^-?\d+(\.\d+)?$/.test(text)) {
    return Number(text)
  }
  return text
}

function buildRulePayload(): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  if (ruleForm.type === 'completeness') {
    params.field = ruleForm.field.trim()
    params.min_ratio = ruleForm.min_ratio
  } else if (ruleForm.type === 'freshness') {
    params.max_age_minutes = ruleForm.max_age_minutes
  } else if (ruleForm.type === 'uniqueness') {
    params.fields = ruleForm.fields.split(',').map((item) => item.trim()).filter(Boolean)
    params.max_duplicate_ratio = ruleForm.max_duplicate_ratio
  } else if (ruleForm.type === 'validity') {
    params.field = ruleForm.field.trim()
    params.max_invalid_ratio = ruleForm.max_invalid_ratio
    if (ruleForm.allowed_values.trim()) {
      params.allowed_values = ruleForm.allowed_values
        .split(',')
        .map((item) => parseLiteral(item))
    }
    if (ruleForm.min_value !== undefined) params.min_value = ruleForm.min_value
    if (ruleForm.max_value !== undefined) params.max_value = ruleForm.max_value
    if (ruleForm.pattern.trim()) params.pattern = ruleForm.pattern.trim()
  } else {
    params.left_field = ruleForm.left_field.trim()
    params.operator = ruleForm.operator
    if (ruleForm.right_field.trim()) {
      params.right_field = ruleForm.right_field.trim()
    } else {
      params.right_value = parseLiteral(ruleForm.right_value)
    }
    if (ruleForm.when_field.trim()) {
      params.when_field = ruleForm.when_field.trim()
      params.when_value = parseLiteral(ruleForm.when_value)
    }
    params.max_invalid_ratio = ruleForm.max_invalid_ratio
  }
  return {
    rule_id: ruleForm.rule_id.trim(),
    name: ruleForm.name.trim(),
    description: ruleForm.description.trim(),
    type: ruleForm.type,
    severity: ruleForm.severity,
    blocking: ruleForm.blocking === 'true',
    enabled: ruleForm.enabled === 'true',
    target: {
      source_id: ruleForm.source_id.trim(),
      entity_type: ruleForm.entity_type.trim(),
      asset_ref: ruleForm.asset_ref.trim(),
    },
    params,
  }
}

function resetRuleForm(): void {
  editingRuleId.value = null
  Object.assign(ruleForm, {
    rule_id: '',
    name: '',
    description: '',
    type: 'completeness',
    severity: 'warning',
    blocking: 'false',
    enabled: 'true',
    source_id: '',
    entity_type: '',
    asset_ref: '',
    field: '',
    min_ratio: 1,
    max_age_minutes: 1440,
    fields: '',
    max_duplicate_ratio: 0,
    allowed_values: '',
    min_value: undefined,
    max_value: undefined,
    pattern: '',
    left_field: '',
    operator: 'eq',
    right_field: '',
    right_value: '',
    when_field: '',
    when_value: '',
    max_invalid_ratio: 0,
  })
}

function openCreateRule(): void {
  resetRuleForm()
  ruleDialogVisible.value = true
}

function editRule(rule: QualityRuleRow): void {
  resetRuleForm()
  editingRuleId.value = rule.rule_id
  const params = rule.params as Record<string, unknown>
  Object.assign(ruleForm, {
    rule_id: rule.rule_id,
    name: rule.name,
    description: rule.description,
    type: rule.type,
    severity: rule.severity,
    blocking: String(rule.blocking),
    enabled: String(rule.enabled),
    source_id: rule.target.source_id || '',
    entity_type: rule.target.entity_type || '',
    asset_ref: rule.target.asset_ref || '',
    field: String(params.field || ''),
    min_ratio: Number(params.min_ratio ?? 1),
    max_age_minutes: Number(params.max_age_minutes ?? 1440),
    fields: Array.isArray(params.fields) ? (params.fields as string[]).join(',') : '',
    max_duplicate_ratio: Number(params.max_duplicate_ratio ?? 0),
    allowed_values: Array.isArray(params.allowed_values)
      ? (params.allowed_values as unknown[]).map((item) => String(item)).join(',')
      : '',
    min_value: params.min_value === undefined || params.min_value === null ? undefined : Number(params.min_value),
    max_value: params.max_value === undefined || params.max_value === null ? undefined : Number(params.max_value),
    pattern: String(params.pattern || ''),
    left_field: String(params.left_field || ''),
    operator: String(params.operator || 'eq'),
    right_field: String(params.right_field || ''),
    right_value: params.right_value === undefined || params.right_value === null ? '' : String(params.right_value),
    when_field: String(params.when_field || ''),
    when_value: params.when_value === undefined || params.when_value === null ? '' : String(params.when_value),
    max_invalid_ratio: Number(params.max_invalid_ratio ?? 0),
  })
  ruleDialogVisible.value = true
}

async function submitRule(): Promise<void> {
  if (!ruleForm.rule_id.trim() || !ruleForm.name.trim()) {
    ElMessage.warning('rule_id 与 name 必填')
    return
  }
  try {
    const payload = buildRulePayload()
    if (editingRuleId.value) {
      await updateQualityRule(editingRuleId.value, payload)
      ElMessage.success('规则已更新（版本号递增）')
    } else {
      await createQualityRule(payload)
      ElMessage.success('规则已创建')
    }
    ruleDialogVisible.value = false
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存规则失败')
  }
}

async function removeRule(ruleId: string): Promise<void> {
  try {
    await deleteQualityRule(ruleId)
    ElMessage.success('规则已删除')
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除规则失败')
  }
}

async function runRules(ruleIds?: string[]): Promise<void> {
  try {
    const payload: { rule_ids?: string[]; as_of?: string } = {}
    if (ruleIds && ruleIds.length) payload.rule_ids = ruleIds
    const run = await runQualityRules(payload)
    latestRun.value = run
    ElMessage.success(
      `质量运行完成：通过 ${run.summary.passed ?? 0}，失败 ${run.summary.failed ?? 0}，告警 ${run.summary.alerts ?? 0}`,
    )
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '运行质量规则失败')
  }
}

async function createProfile(): Promise<void> {
  try {
    const payload: { source_id?: string; entity_type?: string; asset_ref?: string; as_of?: string } = {}
    if (profileForm.source_id.trim()) payload.source_id = profileForm.source_id.trim()
    if (profileForm.entity_type.trim()) payload.entity_type = profileForm.entity_type.trim()
    if (profileForm.asset_ref.trim()) payload.asset_ref = profileForm.asset_ref.trim()
    if (profileForm.as_of.trim()) payload.as_of = profileForm.as_of.trim()
    const profile = await createQualityProfile(payload)
    ElMessage.success(`剖析完成：${profile.event_count} 条事件，${Object.keys(profile.fields).length} 个字段`)
    await loadAll()
    selectedProfileId.value = profile.profile_id
    selectedProfile.value = profile
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '剖析失败')
  }
}

function selectProfile(profileId: string): void {
  selectedProfileId.value = profileId
  selectedProfile.value = profiles.value.find((item) => item.profile_id === profileId) || null
}

async function runDrift(): Promise<void> {
  if (!driftForm.baseline_profile_id || !driftForm.current_profile_id) {
    ElMessage.warning('请选择基线剖析与当前剖析')
    return
  }
  try {
    const payload: {
      baseline_profile_id: string
      current_profile_id: string
      fields?: string[]
      methods?: string[]
    } = {
      baseline_profile_id: driftForm.baseline_profile_id,
      current_profile_id: driftForm.current_profile_id,
      methods: driftForm.methods,
    }
    if (driftForm.field.trim()) payload.fields = [driftForm.field.trim()]
    const response = await computeQualityDrift(payload)
    driftResults.value = response.results
    ElMessage.success(
      `漂移检测完成：${response.results.filter((item) => item.drifted).length} 项漂移，${response.alerts.length} 条告警`,
    )
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '漂移检测失败')
  }
}

function openAlertAction(alert: QualityAlertRow, action: 'ack' | 'resolve' | 'reopen'): void {
  alertActionForm.alert_id = alert.alert_id
  alertActionForm.action = action
  alertActionForm.note = ''
  alertDialogVisible.value = true
}

async function submitAlertAction(): Promise<void> {
  try {
    await updateQualityAlert(alertActionForm.alert_id, {
      action: alertActionForm.action,
      note: alertActionForm.note,
    })
    ElMessage.success('告警已处置')
    alertDialogVisible.value = false
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '处置告警失败')
  }
}

async function runAgentAnalyze(): Promise<void> {
  try {
    const payload: { source_id?: string; entity_type?: string; asset_ref?: string } = {}
    if (agentForm.source_id.trim()) payload.source_id = agentForm.source_id.trim()
    if (agentForm.entity_type.trim()) payload.entity_type = agentForm.entity_type.trim()
    if (agentForm.asset_ref.trim()) payload.asset_ref = agentForm.asset_ref.trim()
    const response = await analyzeQualityAgent(payload)
    analysis.value = response.analysis
    ElMessage.success(
      `分析完成：PII ${response.analysis.pii_detections.length}，规则建议 ${response.analysis.rule_suggestions.length}，元数据建议 ${response.analysis.metadata_suggestions.length}`,
    )
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '治理 Agent 分析失败')
  }
}

async function acceptSuggestion(suggestion: QualitySuggestionRow): Promise<void> {
  try {
    await acceptQualitySuggestion(suggestion.suggestion_id, '前端采纳')
    ElMessage.success('建议已采纳并生效')
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '采纳建议失败')
  }
}

async function rejectSuggestion(suggestion: QualitySuggestionRow): Promise<void> {
  try {
    await rejectQualitySuggestion(suggestion.suggestion_id, '前端拒绝')
    ElMessage.success('建议已拒绝')
    await loadAll()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '拒绝建议失败')
  }
}

async function runDiagnose(): Promise<void> {
  const payload: { alert_id?: string; run_id?: string } = {}
  if (diagnoseForm.alert_id) payload.alert_id = diagnoseForm.alert_id
  else if (diagnoseForm.run_id) payload.run_id = diagnoseForm.run_id
  else {
    ElMessage.warning('请选择告警或运行记录')
    return
  }
  try {
    diagnosis.value = await diagnoseQualityAgent(payload)
    ElMessage.success('根因诊断完成')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '根因诊断失败')
  }
}

function alertTagType(statusValue: string): 'danger' | 'warning' | 'success' {
  if (statusValue === 'open') return 'danger'
  if (statusValue === 'acknowledged') return 'warning'
  return 'success'
}

function severityTagType(value: string): 'info' | 'warning' | 'danger' {
  if (value === 'critical') return 'danger'
  if (value === 'warning') return 'warning'
  return 'info'
}

function suggestionKindLabel(kind: string): string {
  if (kind === 'pii_detection') return 'PII 识别'
  if (kind === 'rule_recommendation') return '规则推荐'
  return '元数据补齐'
}

onMounted(loadAll)
</script>

<template>
  <div class="quality-page uc-page">
    <header class="page-head">
      <div>
        <h1>数据质量与治理</h1>
        <p>五类质量规则、字段剖析、五种漂移检测、告警处置、坏数据阻断与治理 Agent 闭环</p>
      </div>
      <div class="actions">
        <el-button :loading="loading" @click="loadAll">刷新</el-button>
        <el-button type="primary" @click="runRules()">运行全部规则</el-button>
      </div>
    </header>

    <el-alert v-if="errorMessage" :title="errorMessage" type="error" :closable="false" />

    <el-card v-if="status" class="status-card">
      <div class="status-grid">
        <div><div class="label">规则</div><div class="value">{{ status.rules }}（启用 {{ status.rules_enabled }}）</div></div>
        <div><div class="label">运行 / 剖析</div><div class="value">{{ status.runs }} / {{ status.profiles }}</div></div>
        <div><div class="label">未处置告警</div><div class="value">{{ status.alerts_open }}（确认 {{ status.alerts_acknowledged }}，已处置 {{ status.alerts_resolved }}）</div></div>
        <div><div class="label">生效阻断 / 质量 fact</div><div class="value">{{ status.active_blocks }} / {{ status.quality_facts }}</div></div>
        <div><div class="label">待审建议</div><div class="value">{{ status.pending_suggestions }}</div></div>
      </div>
    </el-card>

    <el-tabs v-model="activeTab">
      <el-tab-pane label="规则与运行" name="rules">
        <div class="toolbar">
          <el-button type="primary" @click="openCreateRule">新建规则</el-button>
          <span class="hint">规则以 YAML 声明式持久化，修改自动递增版本号</span>
        </div>
        <el-table :data="rulesDocument?.rules || []" size="small">
          <el-table-column prop="rule_id" label="规则 ID" min-width="210" />
          <el-table-column prop="name" label="名称" min-width="150" />
          <el-table-column prop="type" label="类型" width="110" />
          <el-table-column label="级别" width="90">
            <template #default="{ row }">
              <el-tag :type="severityTagType(row.severity)" size="small">{{ row.severity }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="阻断" width="70">
            <template #default="{ row }">{{ row.blocking ? '是' : '否' }}</template>
          </el-table-column>
          <el-table-column label="启用" width="70">
            <template #default="{ row }">{{ row.enabled ? '是' : '否' }}</template>
          </el-table-column>
          <el-table-column label="目标" min-width="200">
            <template #default="{ row }">{{ targetLabel(row.target) }}</template>
          </el-table-column>
          <el-table-column prop="version" label="版本" width="64" />
          <el-table-column label="操作" width="200">
            <template #default="{ row }">
              <el-button size="small" @click="runRules([row.rule_id])">运行</el-button>
              <el-button size="small" @click="editRule(row)">编辑</el-button>
              <el-button size="small" type="danger" @click="removeRule(row.rule_id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <template v-if="latestRun">
          <h3 class="section-title">最近运行 {{ latestRun.run_id }}</h3>
          <el-alert
            :title="`通过 ${latestRun.summary.passed ?? 0}，失败 ${latestRun.summary.failed ?? 0}，跳过 ${latestRun.summary.skipped ?? 0}，告警 ${latestRun.summary.alerts ?? 0}，阻断 ${latestRun.summary.blocks ?? 0}`"
            :type="(latestRun.summary.failed ?? 0) > 0 ? 'warning' : 'success'"
            :closable="false"
            class="note"
          />
          <el-table :data="latestRun.results" size="small">
            <el-table-column prop="rule_id" label="规则" min-width="200" />
            <el-table-column prop="status" label="状态" width="90" />
            <el-table-column label="得分" width="90">
              <template #default="{ row }">{{ formatNumber(row.score) }}</template>
            </el-table-column>
            <el-table-column prop="message" label="说明" min-width="240" />
            <el-table-column label="告警 / 阻断" width="170">
              <template #default="{ row }">{{ row.alert_id || '—' }} / {{ row.block_id || '—' }}</template>
            </el-table-column>
          </el-table>
        </template>
      </el-tab-pane>

      <el-tab-pane label="剖析与漂移" name="profile">
        <el-card class="block-card">
          <el-form label-width="90px" @submit.prevent="createProfile">
            <el-form-item label="source_id">
              <el-input v-model="profileForm.source_id" clearable placeholder="如 airbyte:salesforce:orders" />
            </el-form-item>
            <el-form-item label="entity_type">
              <el-input v-model="profileForm.entity_type" clearable placeholder="如 order" />
            </el-form-item>
            <el-form-item label="asset_ref">
              <el-input v-model="profileForm.asset_ref" clearable placeholder="可选：analytics.sales.orders" />
            </el-form-item>
            <el-form-item label="as_of">
              <el-input v-model="profileForm.as_of" clearable placeholder="可选：ISO8601，默认当前时间" />
            </el-form-item>
            <el-form-item>
              <el-button type="primary" :loading="loading" @click="createProfile">生成剖析</el-button>
            </el-form-item>
          </el-form>
        </el-card>

        <h3 class="section-title">剖析记录</h3>
        <el-table :data="profiles" size="small" highlight-current-row @current-change="(row: QualityProfileRow | null) => row && selectProfile(row.profile_id)">
          <el-table-column prop="profile_id" label="剖析 ID" min-width="220" />
          <el-table-column label="目标" min-width="200">
            <template #default="{ row }">{{ targetLabel(row.target) }}</template>
          </el-table-column>
          <el-table-column prop="event_count" label="事件数" width="80" />
          <el-table-column label="字段数" width="80">
            <template #default="{ row }">{{ Object.keys(row.fields).length }}</template>
          </el-table-column>
          <el-table-column prop="captured_at" label="采集时间" min-width="170" />
          <el-table-column label="操作" width="110">
            <template #default="{ row }">
              <el-button size="small" @click="selectProfile(row.profile_id)">查看字段</el-button>
            </template>
          </el-table-column>
        </el-table>

        <template v-if="selectedProfile">
          <h3 class="section-title">字段统计：{{ selectedProfile.profile_id }}</h3>
          <el-table :data="Object.values(selectedProfile.fields)" size="small">
            <el-table-column prop="field" label="字段" min-width="140" />
            <el-table-column prop="kind" label="类型" width="90" />
            <el-table-column prop="count" label="总数" width="70" />
            <el-table-column prop="null_count" label="缺失" width="70" />
            <el-table-column prop="distinct_count" label="去重" width="70" />
            <el-table-column label="最小 / 最大 / 均值" min-width="190">
              <template #default="{ row }">
                {{ formatNumber(row.min) }} / {{ formatNumber(row.max) }} / {{ formatNumber(row.mean) }}
              </template>
            </el-table-column>
            <el-table-column label="分布摘要" min-width="220">
              <template #default="{ row }">
                <span v-if="row.bins.length">{{ row.bins.length }} 个直方图 bin</span>
                <span v-else>{{ JSON.stringify(row.value_counts) }}</span>
              </template>
            </el-table-column>
          </el-table>
        </template>

        <el-card class="block-card">
          <h3 class="section-title">漂移检测（KS / PSI / Wasserstein / 卡方 / JS）</h3>
          <el-form label-width="100px">
            <el-form-item label="基线剖析">
              <el-select v-model="driftForm.baseline_profile_id" filterable placeholder="选择基线剖析" style="width: 100%">
                <el-option v-for="item in profiles" :key="item.profile_id" :label="`${item.profile_id}（${item.event_count} 事件）`" :value="item.profile_id" />
              </el-select>
            </el-form-item>
            <el-form-item label="当前剖析">
              <el-select v-model="driftForm.current_profile_id" filterable placeholder="选择当前剖析" style="width: 100%">
                <el-option v-for="item in profiles" :key="item.profile_id" :label="`${item.profile_id}（${item.event_count} 事件）`" :value="item.profile_id" />
              </el-select>
            </el-form-item>
            <el-form-item label="字段">
              <el-input v-model="driftForm.field" clearable placeholder="可选，留空比较全部公共字段" />
            </el-form-item>
            <el-form-item label="方法">
              <el-select v-model="driftForm.methods" multiple style="width: 100%">
                <el-option v-for="method in driftMethods" :key="method" :label="method" :value="method" />
              </el-select>
            </el-form-item>
            <el-form-item>
              <el-button type="primary" @click="runDrift">计算漂移</el-button>
            </el-form-item>
          </el-form>
          <el-table v-if="driftResults.length" :data="driftResults" size="small">
            <el-table-column prop="field" label="字段" min-width="120" />
            <el-table-column prop="method" label="方法" width="120" />
            <el-table-column label="统计量" width="110">
              <template #default="{ row }">{{ formatNumber(row.statistic, 6) }}</template>
            </el-table-column>
            <el-table-column label="阈值" width="90">
              <template #default="{ row }">{{ formatNumber(row.threshold, 4) }}</template>
            </el-table-column>
            <el-table-column label="p 值" width="100">
              <template #default="{ row }">{{ row.p_value === null ? '—' : formatNumber(row.p_value, 6) }}</template>
            </el-table-column>
            <el-table-column label="判定" width="90">
              <template #default="{ row }">
                <el-tag :type="row.drifted ? 'danger' : 'success'" size="small">{{ row.drifted ? '漂移' : '稳定' }}</el-tag>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>

      <el-tab-pane label="告警与阻断" name="alerts">
        <h3 class="section-title">告警（未处置 {{ openAlerts.length }} 条）</h3>
        <el-table :data="alerts" size="small">
          <el-table-column prop="alert_id" label="告警 ID" min-width="210" />
          <el-table-column prop="kind" label="类型" width="120" />
          <el-table-column label="级别" width="90">
            <template #default="{ row }">
              <el-tag :type="severityTagType(row.severity)" size="small">{{ row.severity }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag :type="alertTagType(row.status)" size="small">{{ row.status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="field" label="字段" width="110" />
          <el-table-column prop="message" label="说明" min-width="240" />
          <el-table-column label="处置" width="230">
            <template #default="{ row }">
              <el-button v-if="row.status === 'open'" size="small" @click="openAlertAction(row, 'ack')">确认</el-button>
              <el-button v-if="row.status !== 'resolved'" size="small" type="primary" @click="openAlertAction(row, 'resolve')">处置</el-button>
              <el-button v-if="row.status === 'resolved'" size="small" @click="openAlertAction(row, 'reopen')">重开</el-button>
              <el-button v-if="row.block_id" size="small" type="warning" @click="openAlertAction(row, 'resolve')">释放阻断</el-button>
            </template>
          </el-table-column>
        </el-table>

        <h3 class="section-title">质量阻断</h3>
        <el-table :data="blocks" size="small">
          <el-table-column prop="block_id" label="阻断 ID" min-width="210" />
          <el-table-column prop="rule_id" label="规则" min-width="190" />
          <el-table-column label="目标" min-width="180">
            <template #default="{ row }">{{ targetLabel(row.target) }}</template>
          </el-table-column>
          <el-table-column label="事件范围" min-width="120">
            <template #default="{ row }">
              {{ row.event_ids.length ? `${row.event_ids.length} 条事件` : '整个目标' }}
            </template>
          </el-table-column>
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag :type="row.active ? 'danger' : 'success'" size="small">{{ row.active ? '生效' : '已释放' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="reason" label="原因" min-width="220" />
          <el-table-column prop="released_by" label="释放人" width="110" />
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="治理 Agent" name="agent">
        <el-card class="block-card">
          <el-form label-width="90px">
            <el-form-item label="source_id">
              <el-input v-model="agentForm.source_id" clearable placeholder="可选：限定数据源" />
            </el-form-item>
            <el-form-item label="entity_type">
              <el-input v-model="agentForm.entity_type" clearable placeholder="可选：限定实体类型" />
            </el-form-item>
            <el-form-item label="asset_ref">
              <el-input v-model="agentForm.asset_ref" clearable placeholder="可选：限定资产（用于元数据/打标建议）" />
            </el-form-item>
            <el-form-item>
              <el-button type="primary" @click="runAgentAnalyze">运行治理分析</el-button>
            </el-form-item>
          </el-form>
          <template v-if="analysis">
            <el-alert
              :title="`分析事件 ${analysis.analyzed_events} 条，资产 ${analysis.analyzed_assets} 个，识别 PII 字段 ${analysis.pii_detections.length} 个`"
              type="info"
              :closable="false"
              class="note"
            />
            <el-table v-if="analysis.pii_detections.length" :data="analysis.pii_detections" size="small">
              <el-table-column prop="field" label="敏感字段" min-width="150" />
              <el-table-column prop="category" label="类别" width="130" />
              <el-table-column label="置信度" width="90">
                <template #default="{ row }">{{ formatNumber(row.confidence, 2) }}</template>
              </el-table-column>
              <el-table-column prop="sample_count" label="匹配样本" width="90" />
              <el-table-column prop="suggested_tag" label="建议标签" width="100" />
            </el-table>
            <div v-if="analysis.metadata_suggestions.length" class="block-card">
              <div class="label">元数据补齐建议</div>
              <div v-for="item in analysis.metadata_suggestions" :key="item.asset_ref" class="suggestion-line">
                {{ item.asset_ref }}：新增标签 {{ item.add_tags.join(', ') || '—' }}，补全字段 {{ Object.keys(item.add_fields).join(', ') || '—' }}
              </div>
            </div>
          </template>
        </el-card>

        <h3 class="section-title">治理建议（需人工审阅后采纳才生效）</h3>
        <el-table :data="suggestions" size="small">
          <el-table-column prop="suggestion_id" label="建议 ID" min-width="210" />
          <el-table-column label="类型" width="110">
            <template #default="{ row }">{{ suggestionKindLabel(row.kind) }}</template>
          </el-table-column>
          <el-table-column prop="title" label="标题" min-width="220" />
          <el-table-column prop="description" label="说明" min-width="240" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag :type="row.status === 'accepted' ? 'success' : row.status === 'rejected' ? 'info' : 'warning'" size="small">
                {{ row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="审核" width="170">
            <template #default="{ row }">
              <template v-if="row.status === 'pending'">
                <el-button size="small" type="primary" @click="acceptSuggestion(row)">采纳</el-button>
                <el-button size="small" @click="rejectSuggestion(row)">拒绝</el-button>
              </template>
              <span v-else>{{ row.decided_by || '—' }}</span>
            </template>
          </el-table-column>
        </el-table>

        <el-card class="block-card">
          <h3 class="section-title">根因诊断</h3>
          <el-form label-width="90px">
            <el-form-item label="告警">
              <el-select v-model="diagnoseForm.alert_id" clearable filterable placeholder="选择告警" style="width: 100%">
                <el-option v-for="item in alerts" :key="item.alert_id" :label="`${item.alert_id} · ${item.field || ''} ${item.message}`" :value="item.alert_id" />
              </el-select>
            </el-form-item>
            <el-form-item label="运行记录">
              <el-select v-model="diagnoseForm.run_id" clearable filterable placeholder="或选择质量运行" style="width: 100%">
                <el-option v-for="item in runs" :key="item.run_id" :label="`${item.run_id}（失败 ${item.summary.failed ?? 0}）`" :value="item.run_id" />
              </el-select>
            </el-form-item>
            <el-form-item>
              <el-button type="primary" @click="runDiagnose">诊断根因</el-button>
            </el-form-item>
          </el-form>
          <template v-if="diagnosis">
            <el-alert
              :title="`${diagnosis.root_cause}（置信度 ${formatNumber(diagnosis.confidence, 2)}）`"
              type="warning"
              :closable="false"
              class="note"
            />
            <div class="label">证据</div>
            <ul class="diag-list">
              <li v-for="(item, index) in diagnosis.evidence" :key="`e-${index}`">{{ item }}</li>
            </ul>
            <div class="label">处置建议</div>
            <ul class="diag-list">
              <li v-for="(item, index) in diagnosis.remediation" :key="`r-${index}`">{{ item }}</li>
            </ul>
          </template>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="ruleDialogVisible" :title="editingRuleId ? '编辑质量规则' : '新建质量规则'" width="680px">
      <el-form label-width="100px">
        <el-form-item label="规则 ID">
          <el-input v-model="ruleForm.rule_id" :disabled="Boolean(editingRuleId)" placeholder="qr-xxx" />
        </el-form-item>
        <el-form-item label="名称">
          <el-input v-model="ruleForm.name" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="ruleForm.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="ruleForm.type" style="width: 100%">
            <el-option v-for="item in ruleTypes" :key="item" :label="item" :value="item" />
          </el-select>
        </el-form-item>
        <el-form-item label="级别">
          <el-select v-model="ruleForm.severity" style="width: 100%">
            <el-option v-for="item in severities" :key="item" :label="item" :value="item" />
          </el-select>
        </el-form-item>
        <el-form-item label="阻断">
          <el-select v-model="ruleForm.blocking" style="width: 100%">
            <el-option label="失败时阻断坏数据进入上下文" value="true" />
            <el-option label="仅告警不阻断" value="false" />
          </el-select>
        </el-form-item>
        <el-form-item label="启用">
          <el-select v-model="ruleForm.enabled" style="width: 100%">
            <el-option label="启用" value="true" />
            <el-option label="停用" value="false" />
          </el-select>
        </el-form-item>
        <el-form-item label="source_id">
          <el-input v-model="ruleForm.source_id" clearable />
        </el-form-item>
        <el-form-item label="entity_type">
          <el-input v-model="ruleForm.entity_type" clearable />
        </el-form-item>
        <el-form-item label="asset_ref">
          <el-input v-model="ruleForm.asset_ref" clearable />
        </el-form-item>

        <template v-if="ruleForm.type === 'completeness'">
          <el-form-item label="字段"><el-input v-model="ruleForm.field" /></el-form-item>
          <el-form-item label="最低完整率"><el-input-number v-model="ruleForm.min_ratio" :min="0" :max="1" :step="0.05" /></el-form-item>
        </template>
        <template v-else-if="ruleForm.type === 'freshness'">
          <el-form-item label="最大延迟(分钟)"><el-input-number v-model="ruleForm.max_age_minutes" :min="1" :step="60" /></el-form-item>
        </template>
        <template v-else-if="ruleForm.type === 'uniqueness'">
          <el-form-item label="字段(逗号分隔)"><el-input v-model="ruleForm.fields" placeholder="order_id" /></el-form-item>
          <el-form-item label="最大重复率"><el-input-number v-model="ruleForm.max_duplicate_ratio" :min="0" :max="1" :step="0.05" /></el-form-item>
        </template>
        <template v-else-if="ruleForm.type === 'validity'">
          <el-form-item label="字段"><el-input v-model="ruleForm.field" /></el-form-item>
          <el-form-item label="允许枚举"><el-input v-model="ruleForm.allowed_values" placeholder="可选，逗号分隔，如 华东区,北美区" /></el-form-item>
          <el-form-item label="最小值"><el-input-number v-model="ruleForm.min_value" :step="1" /></el-form-item>
          <el-form-item label="最大值"><el-input-number v-model="ruleForm.max_value" :step="1" /></el-form-item>
          <el-form-item label="正则"><el-input v-model="ruleForm.pattern" placeholder="可选" /></el-form-item>
          <el-form-item label="最大非法率"><el-input-number v-model="ruleForm.max_invalid_ratio" :min="0" :max="1" :step="0.05" /></el-form-item>
        </template>
        <template v-else>
          <el-form-item label="左字段"><el-input v-model="ruleForm.left_field" /></el-form-item>
          <el-form-item label="运算符">
            <el-select v-model="ruleForm.operator" style="width: 100%">
              <el-option v-for="item in operators" :key="item" :label="item" :value="item" />
            </el-select>
          </el-form-item>
          <el-form-item label="右字段"><el-input v-model="ruleForm.right_field" placeholder="与右值二选一" /></el-form-item>
          <el-form-item label="右值"><el-input v-model="ruleForm.right_value" placeholder="与右字段二选一" /></el-form-item>
          <el-form-item label="条件字段"><el-input v-model="ruleForm.when_field" placeholder="可选，仅当条件成立时校验" /></el-form-item>
          <el-form-item label="条件值"><el-input v-model="ruleForm.when_value" placeholder="可选，如 true" /></el-form-item>
          <el-form-item label="最大不一致率"><el-input-number v-model="ruleForm.max_invalid_ratio" :min="0" :max="1" :step="0.05" /></el-form-item>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="ruleDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="submitRule">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="alertDialogVisible" title="告警处置" width="460px">
      <el-form label-width="80px">
        <el-form-item label="动作">
          <el-select v-model="alertActionForm.action" style="width: 100%">
            <el-option label="确认（ack）" value="ack" />
            <el-option label="处置并释放阻断（resolve）" value="resolve" />
            <el-option label="重开（reopen）" value="reopen" />
          </el-select>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="alertActionForm.note" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="alertDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="submitAlertAction">提交</el-button>
      </template>
    </el-dialog>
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
.status-card {
  margin-bottom: 16px;
}
.status-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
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
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}
.section-title {
  margin: 18px 0 10px;
  font-size: 16px;
}
.block-card {
  margin: 14px 0;
}
.note {
  margin: 12px 0;
}
.suggestion-line {
  margin: 6px 0;
  color: #606266;
}
.diag-list {
  margin: 4px 0 12px 18px;
  padding: 0;
  color: #606266;
}
</style>
