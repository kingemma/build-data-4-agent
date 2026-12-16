<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  compileSemanticQuery,
  createMetricVersion,
  createMetricViewVersion,
  getDimensions,
  getMetricLineage,
  getMetrics,
  getMetricViews,
  getOntology,
  getOntologyVersion,
  getSemanticPlans,
  publishOntologyVersion,
  replaySemanticPlan,
  runSemanticQuery,
  updateMetric,
  upsertDimension,
  upsertMetricView,
  type DimensionDefinition,
  type MetricDefinition,
  type MetricEditablePatch,
  type MetricLineage,
  type MetricView,
  type OntologyAction,
  type OntologyDocument,
  type OntologyEntity,
  type OntologyRule,
  type OntologySnapshot,
  type SemanticCompileResult,
  type SemanticPlanRecord,
  type SemanticQueryResult,
} from '../api/client'

const activeTab = ref('metrics')

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback
}

function splitList(value: string): string[] {
  return value
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function pretty(value: unknown): string {
  return JSON.stringify(value, null, 2)
}

// ---- 指标定义 ----
const metrics = ref<MetricDefinition[]>([])
const isLoading = ref(false)
const errorMessage = ref('')
const dialogOpen = ref(false)
const isSaving = ref(false)
const editingUrn = ref('')
const form = ref({
  display_name: '',
  aliasesText: '',
  unit: '',
  confidence: 0,
  claim_template: '',
})
const selectedMetric = computed(() =>
  metrics.value.find((metric) => metric.metric_urn === editingUrn.value) ?? null,
)
const lineageOpen = ref(false)
const lineageLoading = ref(false)
const lineage = ref<MetricLineage | null>(null)

const versionDialogOpen = ref(false)
const versionSaving = ref(false)
const versionSourceUrn = ref('')
const versionForm = ref({
  display_name: '',
  aliasesText: '',
  entity_type: '',
  aggregation: 'count' as MetricDefinition['aggregation'],
  field: '',
  unit: '',
  confidence: 0,
  claim_template: '',
})

async function loadMetrics(): Promise<void> {
  isLoading.value = true
  try {
    metrics.value = await getMetrics()
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = errorText(error, '加载指标失败')
  } finally {
    isLoading.value = false
  }
}

function openEdit(row: MetricDefinition): void {
  editingUrn.value = row.metric_urn
  form.value = {
    display_name: row.display_name,
    aliasesText: row.aliases.join(', '),
    unit: row.unit,
    confidence: row.confidence,
    claim_template: row.claim_template,
  }
  dialogOpen.value = true
}

async function submit(): Promise<void> {
  const displayName = form.value.display_name.trim()
  const aliases = splitList(form.value.aliasesText)
  const confidence = Number(form.value.confidence)
  if (!displayName) {
    ElMessage.warning('请输入显示名')
    return
  }
  if (!Number.isFinite(confidence) || confidence < 0 || confidence > 1) {
    ElMessage.warning('置信度需在 0 到 1 之间')
    return
  }
  const patch: MetricEditablePatch = {
    display_name: displayName,
    aliases,
    unit: form.value.unit.trim(),
    confidence,
    claim_template: form.value.claim_template.trim(),
  }
  isSaving.value = true
  try {
    await updateMetric(editingUrn.value, patch)
    dialogOpen.value = false
    ElMessage.success('指标已保存并写回语义定义')
    await loadMetrics()
  } catch (error) {
    ElMessage.error(errorText(error, '保存失败'))
  } finally {
    isSaving.value = false
  }
}

function openVersion(row: MetricDefinition): void {
  versionSourceUrn.value = row.metric_urn
  versionForm.value = {
    display_name: row.display_name,
    aliasesText: row.aliases.join(', '),
    entity_type: row.entity_type,
    aggregation: row.aggregation,
    field: row.field,
    unit: row.unit,
    confidence: row.confidence,
    claim_template: row.claim_template,
  }
  versionDialogOpen.value = true
}

async function submitVersion(): Promise<void> {
  const displayName = versionForm.value.display_name.trim()
  const field = versionForm.value.field.trim()
  const entityType = versionForm.value.entity_type.trim()
  const confidence = Number(versionForm.value.confidence)
  if (!displayName || !field || !entityType) {
    ElMessage.warning('显示名、实体与来源字段必填')
    return
  }
  if (!Number.isFinite(confidence) || confidence < 0 || confidence > 1) {
    ElMessage.warning('置信度需在 0 到 1 之间')
    return
  }
  versionSaving.value = true
  try {
    const result = await createMetricVersion(versionSourceUrn.value, {
      display_name: displayName,
      aliases: splitList(versionForm.value.aliasesText),
      entity_type: entityType,
      aggregation: versionForm.value.aggregation,
      field,
      unit: versionForm.value.unit.trim(),
      confidence,
      claim_template: versionForm.value.claim_template.trim(),
    })
    versionDialogOpen.value = false
    ElMessage.success(`已创建指标新版本 ${result.created.metric_urn}`)
    await Promise.all([loadMetrics(), loadOntology()])
  } catch (error) {
    ElMessage.error(errorText(error, '创建版本失败'))
  } finally {
    versionSaving.value = false
  }
}

async function openLineage(row: MetricDefinition): Promise<void> {
  lineageOpen.value = true
  lineageLoading.value = true
  lineage.value = null
  try {
    lineage.value = await getMetricLineage(row.metric_urn)
  } catch (error) {
    lineageOpen.value = false
    ElMessage.error(errorText(error, '加载血缘失败'))
  } finally {
    lineageLoading.value = false
  }
}

// ---- 本体模型 ----
const ontologySnapshot = ref<OntologySnapshot | null>(null)
const ontologyLoading = ref(false)
const publishDialogOpen = ref(false)
const publishSaving = ref(false)
const ontologyDraft = ref<OntologyDocument | null>(null)
const historyOpen = ref(false)
const historyVersion = ref('')
const historyDocument = ref<OntologyDocument | null>(null)

const metricUrns = computed(() => metrics.value.map((metric) => metric.metric_urn))
const entityTypes = computed(() =>
  (ontologyDraft.value?.entities ?? []).map((entity) => entity.entity_type),
)

async function loadOntology(): Promise<void> {
  ontologyLoading.value = true
  try {
    ontologySnapshot.value = await getOntology()
  } catch (error) {
    errorMessage.value = errorText(error, '加载本体失败')
  } finally {
    ontologyLoading.value = false
  }
}

function nextVersion(version: string): string {
  const parts = version.split('.').map(Number)
  if (parts.length !== 3 || parts.some((item) => Number.isNaN(item))) return version
  return `${parts[0]}.${parts[1] + 1}.0`
}

function openPublish(): void {
  const current = ontologySnapshot.value?.ontology
  if (!current) return
  const draft = JSON.parse(JSON.stringify(current)) as OntologyDocument
  draft.version = nextVersion(current.version)
  ontologyDraft.value = draft
  publishDialogOpen.value = true
}

function addAttribute(entity: OntologyEntity): void {
  entity.attributes.push({
    name: '',
    display_name: '',
    data_type: 'string',
    source_field: '',
    description: '',
  })
}

function removeAttribute(entity: OntologyEntity, index: number): void {
  entity.attributes.splice(index, 1)
}

function updateEntityKeywords(entity: OntologyEntity, value: string | number): void {
  entity.keywords = splitList(String(value))
}

function addRelation(): void {
  const draft = ontologyDraft.value
  if (!draft || !draft.entities.length) return
  const first = draft.entities[0].entity_type
  draft.relations.push({
    name: '',
    from_entity: first,
    to_entity: first,
    left_field: '',
    right_field: '',
    join_type: 'left',
    cardinality: 'many_to_one',
    description: '',
  })
}

function removeRelation(index: number): void {
  ontologyDraft.value?.relations.splice(index, 1)
}

function addRule(kind: 'disambiguation' | 'validation'): void {
  const draft = ontologyDraft.value
  if (!draft) return
  if (kind === 'disambiguation') {
    draft.rules.push({
      id: `rule_${Date.now()}`,
      kind: 'disambiguation',
      description: '',
      scope: 'query',
      when: { mentions: [], terms: [] },
      then: { metric_urn: metricUrns.value[0] ?? '' },
      condition: {},
    })
  } else {
    draft.rules.push({
      id: `rule_${Date.now()}`,
      kind: 'validation',
      description: '',
      scope: 'metric',
      when: {},
      then: {},
      condition: { require: 'field_mapping' },
    })
  }
}

function removeRule(index: number): void {
  ontologyDraft.value?.rules.splice(index, 1)
}

function updateRuleList(
  rule: OntologyRule,
  key: 'mentions' | 'terms',
  value: string | number,
): void {
  rule.when = { ...rule.when, [key]: splitList(String(value)) }
}

function ruleListText(rule: OntologyRule, key: 'mentions' | 'terms'): string {
  return (rule.when?.[key] ?? []).join(', ')
}

function addAction(): void {
  ontologyDraft.value?.actions.push({
    name: '',
    display_name: '',
    operation: 'aggregate',
    description: '',
    keywords: [],
    metric_urns: [],
    required_scopes: [],
    dimensions_required: false,
  })
}

function removeAction(index: number): void {
  ontologyDraft.value?.actions.splice(index, 1)
}

function updateActionList(
  action: OntologyAction,
  key: 'keywords' | 'required_scopes' | 'metric_urns',
  value: string | number,
): void {
  action[key] = splitList(String(value))
}

function actionListText(action: OntologyAction, key: 'keywords' | 'required_scopes'): string {
  return action[key].join(', ')
}

async function submitPublish(): Promise<void> {
  const draft = ontologyDraft.value
  if (!draft) return
  if (!draft.version.trim() || !draft.description.trim()) {
    ElMessage.warning('版本号与描述必填')
    return
  }
  publishSaving.value = true
  try {
    const result = await publishOntologyVersion(draft)
    publishDialogOpen.value = false
    ElMessage.success(`已发布本体版本 ${result.ontology.version}`)
    await Promise.all([loadOntology(), loadMetricViews()])
  } catch (error) {
    ElMessage.error(errorText(error, '发布本体失败'))
  } finally {
    publishSaving.value = false
  }
}

async function viewOntologyVersion(version: string): Promise<void> {
  historyVersion.value = version
  try {
    const current = ontologySnapshot.value?.ontology
    historyDocument.value =
      current && current.version === version
        ? current
        : await getOntologyVersion(version)
    historyOpen.value = true
  } catch (error) {
    ElMessage.error(errorText(error, '加载本体版本失败'))
  }
}

// ---- 视图与维度 ----
const dimensions = ref<DimensionDefinition[]>([])
const views = ref<MetricView[]>([])
const dimensionDialogOpen = ref(false)
const dimensionEditing = ref(false)
const dimensionSaving = ref(false)
const dimensionForm = ref({
  name: '',
  display_name: '',
  entity_type: 'order',
  source_field: '',
  kind: 'categorical' as DimensionDefinition['kind'],
  allowedText: '',
  description: '',
})
const viewDialogOpen = ref(false)
const viewEditing = ref(false)
const viewSaving = ref(false)
const viewForm = ref({
  view_urn: '',
  display_name: '',
  description: '',
  metrics: [] as string[],
  dimensions: [] as string[],
  scopesText: 'sales:read',
})

async function loadMetricViews(): Promise<void> {
  try {
    const [dimensionRows, viewResult] = await Promise.all([
      getDimensions(),
      getMetricViews(),
    ])
    dimensions.value = dimensionRows
    views.value = viewResult.views
  } catch (error) {
    errorMessage.value = errorText(error, '加载视图与维度失败')
  }
}

function openDimension(row?: DimensionDefinition): void {
  if (row) {
    dimensionEditing.value = true
    dimensionForm.value = {
      name: row.name,
      display_name: row.display_name,
      entity_type: row.entity_type,
      source_field: row.source_field,
      kind: row.kind,
      allowedText: row.allowed_values.join(', '),
      description: row.description,
    }
  } else {
    dimensionEditing.value = false
    dimensionForm.value = {
      name: '',
      display_name: '',
      entity_type: 'order',
      source_field: '',
      kind: 'categorical',
      allowedText: '',
      description: '',
    }
  }
  dimensionDialogOpen.value = true
}

async function submitDimension(): Promise<void> {
  const formValue = dimensionForm.value
  if (!formValue.name.trim() || !formValue.display_name.trim()) {
    ElMessage.warning('维度名称与显示名必填')
    return
  }
  dimensionSaving.value = true
  try {
    if (dimensionEditing.value) {
      await upsertDimension({
        name: formValue.name.trim(),
        display_name: formValue.display_name.trim(),
        allowed_values: splitList(formValue.allowedText),
        description: formValue.description.trim(),
      })
    } else {
      await upsertDimension({
        name: formValue.name.trim(),
        display_name: formValue.display_name.trim(),
        entity_type: formValue.entity_type,
        source_field: formValue.source_field.trim(),
        kind: formValue.kind,
        allowed_values: splitList(formValue.allowedText),
        description: formValue.description.trim(),
      })
    }
    dimensionDialogOpen.value = false
    ElMessage.success('维度已保存')
    await Promise.all([loadMetricViews(), loadOntology()])
  } catch (error) {
    ElMessage.error(errorText(error, '保存维度失败'))
  } finally {
    dimensionSaving.value = false
  }
}

function openView(row?: MetricView): void {
  if (row) {
    viewEditing.value = true
    viewForm.value = {
      view_urn: row.view_urn,
      display_name: row.display_name,
      description: row.description,
      metrics: [...row.metrics],
      dimensions: [...row.dimensions],
      scopesText: row.scopes.join(', '),
    }
  } else {
    viewEditing.value = false
    viewForm.value = {
      view_urn: 'urn:view:custom_view:v1',
      display_name: '',
      description: '',
      metrics: [],
      dimensions: [],
      scopesText: 'sales:read',
    }
  }
  viewDialogOpen.value = true
}

async function submitView(mode: 'upsert' | 'version'): Promise<void> {
  const formValue = viewForm.value
  if (!formValue.view_urn.trim() || !formValue.display_name.trim()) {
    ElMessage.warning('视图 URN 与显示名必填')
    return
  }
  const scopes = splitList(formValue.scopesText)
  viewSaving.value = true
  try {
    if (mode === 'version' && viewEditing.value) {
      const created = await createMetricViewVersion(formValue.view_urn.trim(), {
        display_name: formValue.display_name.trim(),
        description: formValue.description.trim(),
        metrics: formValue.metrics,
        dimensions: formValue.dimensions,
        scopes,
      })
      ElMessage.success(`已创建视图新版本 ${created.view_urn}`)
    } else if (viewEditing.value) {
      await upsertMetricView({
        view_urn: formValue.view_urn.trim(),
        display_name: formValue.display_name.trim(),
        description: formValue.description.trim(),
        scopes,
      })
      ElMessage.success('视图展示配置已保存')
    } else {
      await upsertMetricView({
        view_urn: formValue.view_urn.trim(),
        display_name: formValue.display_name.trim(),
        description: formValue.description.trim(),
        metrics: formValue.metrics,
        dimensions: formValue.dimensions,
        scopes,
      })
      ElMessage.success('视图已创建')
    }
    viewDialogOpen.value = false
    await Promise.all([loadMetricViews(), loadOntology()])
  } catch (error) {
    ElMessage.error(errorText(error, '保存视图失败'))
  } finally {
    viewSaving.value = false
  }
}

// ---- 语义编译与回放 ----
const compilerQuery = ref('按区域订单金额')
const compilerAsOf = ref('')
const compilerDimensionsText = ref('')
const compileLoading = ref(false)
const compileError = ref('')
const compileResult = ref<SemanticCompileResult | null>(null)
const queryResult = ref<SemanticQueryResult | null>(null)
const plans = ref<SemanticPlanRecord[]>([])
const selectedPlan = ref<SemanticPlanRecord | null>(null)

const activePlan = computed(() => queryResult.value?.plan ?? compileResult.value?.plan ?? null)

async function loadPlans(): Promise<void> {
  try {
    plans.value = await getSemanticPlans()
  } catch (error) {
    errorMessage.value = errorText(error, '加载语义计划失败')
  }
}

function compilerPayload() {
  const payload: { query: string; as_of?: string; dimensions?: string[] } = {
    query: compilerQuery.value.trim(),
  }
  if (compilerAsOf.value.trim()) payload.as_of = compilerAsOf.value.trim()
  const dimensions = splitList(compilerDimensionsText.value)
  if (dimensions.length) payload.dimensions = dimensions
  return payload
}

async function submitCompile(execute: boolean): Promise<void> {
  const payload = compilerPayload()
  if (!payload.query) {
    ElMessage.warning('请输入查询语句')
    return
  }
  compileLoading.value = true
  compileError.value = ''
  try {
    if (execute) {
      queryResult.value = await runSemanticQuery(payload)
      compileResult.value = {
        plan: queryResult.value.plan,
        views: queryResult.value.views,
        dimensions: queryResult.value.dimensions,
      }
    } else {
      compileResult.value = await compileSemanticQuery(payload)
      queryResult.value = null
    }
    selectedPlan.value = null
    await loadPlans()
  } catch (error) {
    compileError.value = errorText(error, '语义编译失败')
    compileResult.value = null
    queryResult.value = null
  } finally {
    compileLoading.value = false
  }
}

async function replayPlan(planId: string): Promise<void> {
  compileLoading.value = true
  compileError.value = ''
  try {
    queryResult.value = await replaySemanticPlan(planId)
    compileResult.value = {
      plan: queryResult.value.plan,
      views: queryResult.value.views,
      dimensions: queryResult.value.dimensions,
    }
    selectedPlan.value = null
    ElMessage.success('计划回放完成，哈希校验一致')
    await loadPlans()
  } catch (error) {
    compileError.value = errorText(error, '计划回放失败')
  } finally {
    compileLoading.value = false
  }
}

function selectPlan(record: SemanticPlanRecord): void {
  selectedPlan.value = record
  compilerQuery.value = record.query
  compilerAsOf.value = record.plan.as_of
  compilerDimensionsText.value = record.plan.dimensions.join(', ')
  compileResult.value = {
    plan: record.plan,
    views: [],
    dimensions: [],
  }
  queryResult.value = null
  compileError.value = ''
}

function formatGroup(group: Record<string, string>): string {
  const entries = Object.entries(group)
  return entries.length ? entries.map(([key, value]) => `${key}=${value}`).join('，') : '全部'
}

async function reloadAll(): Promise<void> {
  await Promise.all([loadMetrics(), loadOntology(), loadMetricViews(), loadPlans()])
}

onMounted(reloadAll)
</script>

<template>
  <div class="semantics-page uc-page">
    <header class="page-head">
      <div>
        <h1>语义层</h1>
        <p>本体、指标、视图与维度全部声明式版本化；确定性编译不依赖 LLM，口径变更必须升版本</p>
      </div>
      <div class="actions">
        <el-button @click="reloadAll">刷新</el-button>
      </div>
    </header>

    <el-alert
      v-if="errorMessage"
      :title="errorMessage"
      type="error"
      show-icon
      class="error-alert"
    />

    <el-tabs v-model="activeTab">
      <el-tab-pane label="指标定义" name="metrics">
        <el-table :data="metrics" v-loading="isLoading" border>
          <el-table-column prop="metric_urn" label="指标 URN" min-width="250" />
          <el-table-column prop="display_name" label="显示名" min-width="140" />
          <el-table-column prop="entity_type" label="实体" width="110" />
          <el-table-column prop="aggregation" label="聚合方式" width="100" />
          <el-table-column label="置信度" width="90">
            <template #default="{ row }">{{ row.confidence.toFixed(2) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="260" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="openEdit(row)">编辑</el-button>
              <el-button size="small" text @click="openVersion(row)">新建版本</el-button>
              <el-button size="small" text @click="openLineage(row)">血缘</el-button>
            </template>
          </el-table-column>
        </el-table>

        <el-dialog v-model="dialogOpen" title="编辑指标展示配置" width="560px">
          <el-alert
            title="指标 URN、实体、聚合方式与来源字段属于口径定义，不可原地修改"
            type="info"
            :closable="false"
            class="notice"
          />
          <el-form label-position="top">
            <el-form-item label="指标 URN">
              <el-input :model-value="editingUrn" disabled class="mono" />
            </el-form-item>
            <el-form-item v-if="selectedMetric" label="当前口径">
              <div class="caliber mono">
                {{ selectedMetric.entity_type }} / {{ selectedMetric.aggregation }} /
                {{ selectedMetric.field }}
              </div>
            </el-form-item>
            <el-form-item label="显示名">
              <el-input v-model="form.display_name" />
            </el-form-item>
            <el-form-item label="别名（逗号分隔）">
              <el-input v-model="form.aliasesText" />
            </el-form-item>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="单位">
                  <el-input v-model="form.unit" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="置信度">
                  <el-input
                    v-model.number="form.confidence"
                    type="number"
                    min="0"
                    max="1"
                    step="0.01"
                  />
                </el-form-item>
              </el-col>
            </el-row>
            <el-form-item label="结论模板">
              <el-input v-model="form.claim_template" type="textarea" :rows="3" />
            </el-form-item>
          </el-form>
          <template #footer>
            <el-button @click="dialogOpen = false">取消</el-button>
            <el-button type="primary" :loading="isSaving" @click="submit">保存</el-button>
          </template>
        </el-dialog>

        <el-dialog v-model="versionDialogOpen" title="新建指标版本（升 vN）" width="620px">
          <el-alert
            title="口径变更的唯一路径：保存后将生成 vN+1 新指标 URN，旧版本保留用于历史血缘，并复制有效字段映射"
            type="warning"
            :closable="false"
            class="notice"
          />
          <el-form label-position="top">
            <el-form-item label="来源指标 URN">
              <el-input :model-value="versionSourceUrn" disabled class="mono" />
            </el-form-item>
            <el-form-item label="显示名">
              <el-input v-model="versionForm.display_name" />
            </el-form-item>
            <el-form-item label="别名（逗号分隔）">
              <el-input v-model="versionForm.aliasesText" />
            </el-form-item>
            <el-row :gutter="12">
              <el-col :span="8">
                <el-form-item label="实体">
                  <el-select v-model="versionForm.entity_type" style="width: 100%">
                    <el-option label="订单 (order)" value="order" />
                    <el-option label="设备 (device)" value="device" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="聚合方式">
                  <el-select v-model="versionForm.aggregation" style="width: 100%">
                    <el-option label="count" value="count" />
                    <el-option label="sum" value="sum" />
                    <el-option label="rate" value="rate" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="来源字段">
                  <el-input v-model="versionForm.field" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="12">
              <el-col :span="8">
                <el-form-item label="单位">
                  <el-input v-model="versionForm.unit" />
                </el-form-item>
              </el-col>
              <el-col :span="8">
                <el-form-item label="置信度">
                  <el-input v-model.number="versionForm.confidence" type="number" min="0" max="1" step="0.01" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-form-item label="结论模板">
              <el-input v-model="versionForm.claim_template" type="textarea" :rows="2" />
            </el-form-item>
          </el-form>
          <template #footer>
            <el-button @click="versionDialogOpen = false">取消</el-button>
            <el-button type="primary" :loading="versionSaving" @click="submitVersion">创建新版本</el-button>
          </template>
        </el-dialog>

        <el-drawer v-model="lineageOpen" title="指标血缘" size="480px">
          <div v-loading="lineageLoading">
            <template v-if="lineage">
              <p class="drawer-subtitle mono">{{ lineage.metric_urn }}</p>
              <el-table :data="lineage.mappings" border size="small">
                <el-table-column prop="source_schema" label="来源 Schema" min-width="140" />
                <el-table-column prop="source_field" label="字段" min-width="120" />
                <el-table-column label="资产 / 列血缘" min-width="220">
                  <template #default="{ row }">
                    <template v-if="row.asset_ref">
                      <div class="mono">{{ row.asset_ref }}</div>
                      <div class="mono lineage-column">{{ row.asset_ref }}.{{ row.source_field }}</div>
                    </template>
                    <span v-else class="hint">未登记资产</span>
                  </template>
                </el-table-column>
                <el-table-column prop="transform" label="转换" width="90" />
                <el-table-column prop="valid_from" label="生效时间" min-width="170" />
              </el-table>
              <el-empty v-if="!lineage.mappings.length" description="该指标暂无字段映射" />
            </template>
            <el-empty v-else-if="!lineageLoading" description="暂无血缘数据" />
          </div>
        </el-drawer>
      </el-tab-pane>

      <el-tab-pane label="本体模型" name="ontology">
        <div v-loading="ontologyLoading">
          <template v-if="ontologySnapshot">
            <div class="toolbar">
              <div class="summary">
                <el-tag type="success">当前版本 {{ ontologySnapshot.ontology.version }}</el-tag>
                <span class="summary-text">{{ ontologySnapshot.ontology.description }}</span>
              </div>
              <el-button type="primary" @click="openPublish">发布新版本</el-button>
            </div>

            <el-table :data="ontologySnapshot.ontology.entities" border class="section-table">
              <el-table-column prop="entity_type" label="实体" width="110" />
              <el-table-column prop="display_name" label="显示名" width="120" />
              <el-table-column label="属性" min-width="300">
                <template #default="{ row }">
                  <el-tag v-for="attribute in row.attributes" :key="attribute.name" class="tag-gap" type="info">
                    {{ attribute.name }} · {{ attribute.source_field }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="绑定指标" min-width="280">
                <template #default="{ row }">
                  <div v-for="urn in row.metric_urns" :key="urn" class="mono">{{ urn }}</div>
                </template>
              </el-table-column>
            </el-table>

            <h3 class="section-title">关系</h3>
            <el-table :data="ontologySnapshot.ontology.relations" border size="small" class="section-table">
              <el-table-column prop="name" label="关系" min-width="170" />
              <el-table-column label="方向" min-width="150">
                <template #default="{ row }">{{ row.from_entity }} → {{ row.to_entity }}</template>
              </el-table-column>
              <el-table-column label="join 字段" min-width="170">
                <template #default="{ row }">{{ row.left_field }} = {{ row.right_field }}</template>
              </el-table-column>
              <el-table-column prop="cardinality" label="基数" width="130" />
              <el-table-column prop="description" label="描述" min-width="180" />
            </el-table>

            <h3 class="section-title">规则</h3>
            <el-table :data="ontologySnapshot.ontology.rules" border size="small" class="section-table">
              <el-table-column prop="id" label="规则 ID" min-width="210" />
              <el-table-column prop="kind" label="类型" width="120" />
              <el-table-column prop="description" label="描述" min-width="260" />
              <el-table-column label="条件 / 目标" min-width="260">
                <template #default="{ row }">
                  <span class="mono">
                    {{ row.kind === 'disambiguation'
                      ? `mentions=${(row.when.mentions || []).join('/')} terms=${(row.when.terms || []).join('/')} → ${row.then.metric_urn || ''}`
                      : `scope=${row.scope} require=${row.condition.require || ''}` }}
                  </span>
                </template>
              </el-table-column>
            </el-table>

            <h3 class="section-title">动作</h3>
            <el-table :data="ontologySnapshot.ontology.actions" border size="small" class="section-table">
              <el-table-column prop="name" label="动作" min-width="160" />
              <el-table-column prop="display_name" label="显示名" width="130" />
              <el-table-column prop="operation" label="操作" width="170" />
              <el-table-column label="关键词" min-width="180">
                <template #default="{ row }">{{ (row.keywords || []).join(', ') || '—' }}</template>
              </el-table-column>
              <el-table-column prop="description" label="描述" min-width="200" />
            </el-table>

            <h3 class="section-title">版本历史</h3>
            <el-table :data="ontologySnapshot.versions" border size="small">
              <el-table-column prop="version" label="版本" width="140" />
              <el-table-column label="状态" width="120">
                <template #default="{ row }">
                  <el-tag :type="row.active ? 'success' : 'info'">{{ row.active ? '当前生效' : '已归档' }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="140">
                <template #default="{ row }">
                  <el-button size="small" text type="primary" @click="viewOntologyVersion(row.version)">查看</el-button>
                </template>
              </el-table-column>
            </el-table>
          </template>
          <el-empty v-else-if="!ontologyLoading" description="尚未加载本体" />
        </div>

        <el-dialog v-model="publishDialogOpen" title="发布本体新版本" width="900px" top="4vh">
          <el-alert
            title="已发布版本不可原地覆盖：修改后必须使用更大的版本号发布，旧版本将自动归档"
            type="warning"
            :closable="false"
            class="notice"
          />
          <template v-if="ontologyDraft">
            <el-row :gutter="12">
              <el-col :span="8">
                <el-form-item label="新版本号">
                  <el-input v-model="ontologyDraft.version" class="mono" />
                </el-form-item>
              </el-col>
              <el-col :span="16">
                <el-form-item label="版本描述">
                  <el-input v-model="ontologyDraft.description" />
                </el-form-item>
              </el-col>
            </el-row>

            <h3 class="section-title">实体与属性</h3>
            <el-card v-for="entity in ontologyDraft.entities" :key="entity.entity_type" class="entity-card" shadow="never">
              <div class="entity-head">
                <strong>{{ entity.display_name }}</strong>
                <span class="mono">{{ entity.entity_type }} / id={{ entity.id_field }}</span>
              </div>
              <el-form label-position="top">
                <el-row :gutter="12">
                  <el-col :span="12">
                    <el-form-item label="实体线索关键词（逗号分隔）">
                      <el-input
                        :model-value="entity.keywords.join(', ')"
                        @update:model-value="updateEntityKeywords(entity, $event)"
                      />
                    </el-form-item>
                  </el-col>
                  <el-col :span="12">
                    <el-form-item label="绑定指标 URN">
                      <el-select v-model="entity.metric_urns" multiple style="width: 100%">
                        <el-option v-for="urn in metricUrns" :key="urn" :label="urn" :value="urn" />
                      </el-select>
                    </el-form-item>
                  </el-col>
                </el-row>
              </el-form>
              <el-table :data="entity.attributes" border size="small">
                <el-table-column label="属性名" min-width="120">
                  <template #default="{ row }"><el-input v-model="row.name" size="small" /></template>
                </el-table-column>
                <el-table-column label="显示名" min-width="120">
                  <template #default="{ row }"><el-input v-model="row.display_name" size="small" /></template>
                </el-table-column>
                <el-table-column label="类型" width="130">
                  <template #default="{ row }">
                    <el-select v-model="row.data_type" size="small">
                      <el-option label="string" value="string" />
                      <el-option label="decimal" value="decimal" />
                      <el-option label="integer" value="integer" />
                      <el-option label="boolean" value="boolean" />
                      <el-option label="datetime" value="datetime" />
                    </el-select>
                  </template>
                </el-table-column>
                <el-table-column label="来源字段" min-width="120">
                  <template #default="{ row }"><el-input v-model="row.source_field" size="small" /></template>
                </el-table-column>
                <el-table-column label="描述" min-width="160">
                  <template #default="{ row }"><el-input v-model="row.description" size="small" /></template>
                </el-table-column>
                <el-table-column label="操作" width="80">
                  <template #default="{ $index }">
                    <el-button size="small" text type="danger" @click="removeAttribute(entity, $index)">删除</el-button>
                  </template>
                </el-table-column>
              </el-table>
              <el-button size="small" class="add-button" @click="addAttribute(entity)">新增属性</el-button>
            </el-card>

            <h3 class="section-title">关系</h3>
            <el-table :data="ontologyDraft.relations" border size="small">
              <el-table-column label="关系名" min-width="150">
                <template #default="{ row }"><el-input v-model="row.name" size="small" /></template>
              </el-table-column>
              <el-table-column label="起点实体" width="130">
                <template #default="{ row }">
                  <el-select v-model="row.from_entity" size="small">
                    <el-option v-for="item in entityTypes" :key="item" :label="item" :value="item" />
                  </el-select>
                </template>
              </el-table-column>
              <el-table-column label="终点实体" width="130">
                <template #default="{ row }">
                  <el-select v-model="row.to_entity" size="small">
                    <el-option v-for="item in entityTypes" :key="item" :label="item" :value="item" />
                  </el-select>
                </template>
              </el-table-column>
              <el-table-column label="左字段" min-width="110">
                <template #default="{ row }"><el-input v-model="row.left_field" size="small" /></template>
              </el-table-column>
              <el-table-column label="右字段" min-width="110">
                <template #default="{ row }"><el-input v-model="row.right_field" size="small" /></template>
              </el-table-column>
              <el-table-column label="join 类型" width="100">
                <template #default="{ row }">
                  <el-select v-model="row.join_type" size="small">
                    <el-option label="left" value="left" />
                    <el-option label="inner" value="inner" />
                  </el-select>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="70">
                <template #default="{ $index }">
                  <el-button size="small" text type="danger" @click="removeRelation($index)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <el-button size="small" class="add-button" @click="addRelation">新增关系</el-button>

            <h3 class="section-title">规则</h3>
            <el-table :data="ontologyDraft.rules" border size="small">
              <el-table-column label="规则 ID" min-width="170">
                <template #default="{ row }"><el-input v-model="row.id" size="small" /></template>
              </el-table-column>
              <el-table-column prop="kind" label="类型" width="120" />
              <el-table-column label="描述" min-width="180">
                <template #default="{ row }"><el-input v-model="row.description" size="small" /></template>
              </el-table-column>
              <el-table-column label="条件 / 目标" min-width="340">
                <template #default="{ row }">
                  <template v-if="row.kind === 'disambiguation'">
                    <el-input
                      size="small"
                      placeholder="mentions（逗号分隔）"
                      :model-value="ruleListText(row, 'mentions')"
                      @update:model-value="updateRuleList(row, 'mentions', $event)"
                    />
                    <el-input
                      size="small"
                      class="stack-input"
                      placeholder="terms（逗号分隔）"
                      :model-value="ruleListText(row, 'terms')"
                      @update:model-value="updateRuleList(row, 'terms', $event)"
                    />
                    <el-select v-model="row.then.metric_urn" size="small" class="stack-input" placeholder="消歧目标指标">
                      <el-option v-for="urn in metricUrns" :key="urn" :label="urn" :value="urn" />
                    </el-select>
                  </template>
                  <template v-else>
                    <el-select v-model="row.condition.require" size="small" placeholder="校验类型">
                      <el-option label="field_mapping" value="field_mapping" />
                      <el-option label="entity_binding" value="entity_binding" />
                      <el-option label="join_path" value="join_path" />
                    </el-select>
                  </template>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="70">
                <template #default="{ $index }">
                  <el-button size="small" text type="danger" @click="removeRule($index)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <div class="add-row">
              <el-button size="small" @click="addRule('disambiguation')">新增消歧规则</el-button>
              <el-button size="small" @click="addRule('validation')">新增校验规则</el-button>
            </div>

            <h3 class="section-title">动作</h3>
            <el-table :data="ontologyDraft.actions" border size="small">
              <el-table-column label="动作名" min-width="140">
                <template #default="{ row }"><el-input v-model="row.name" size="small" /></template>
              </el-table-column>
              <el-table-column label="显示名" min-width="130">
                <template #default="{ row }"><el-input v-model="row.display_name" size="small" /></template>
              </el-table-column>
              <el-table-column label="操作" width="190">
                <template #default="{ row }">
                  <el-select v-model="row.operation" size="small">
                    <el-option label="aggregate" value="aggregate" />
                    <el-option label="aggregate_by_dimension" value="aggregate_by_dimension" />
                    <el-option label="trend" value="trend" />
                  </el-select>
                </template>
              </el-table-column>
              <el-table-column label="关键词" min-width="170">
                <template #default="{ row }">
                  <el-input
                    size="small"
                    :model-value="actionListText(row, 'keywords')"
                    @update:model-value="updateActionList(row, 'keywords', $event)"
                  />
                </template>
              </el-table-column>
              <el-table-column label="操作" width="70">
                <template #default="{ $index }">
                  <el-button size="small" text type="danger" @click="removeAction($index)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <el-button size="small" class="add-button" @click="addAction">新增动作</el-button>
          </template>
          <template #footer>
            <el-button @click="publishDialogOpen = false">取消</el-button>
            <el-button type="primary" :loading="publishSaving" @click="submitPublish">发布新版本</el-button>
          </template>
        </el-dialog>

        <el-dialog v-model="historyOpen" :title="`本体版本 ${historyVersion}`" width="760px" top="6vh">
          <pre v-if="historyDocument" class="json-block">{{ pretty(historyDocument) }}</pre>
          <template #footer>
            <el-button @click="historyOpen = false">关闭</el-button>
          </template>
        </el-dialog>
      </el-tab-pane>

      <el-tab-pane label="视图与维度" name="views">
        <div class="toolbar">
          <h3 class="section-title inline">维度定义</h3>
          <el-button size="small" type="primary" @click="openDimension()">新增维度</el-button>
        </div>
        <el-table :data="dimensions" border size="small" class="section-table">
          <el-table-column prop="name" label="维度名" width="130" />
          <el-table-column prop="display_name" label="显示名" width="120" />
          <el-table-column prop="entity_type" label="实体" width="100" />
          <el-table-column prop="source_field" label="来源字段" width="140" />
          <el-table-column prop="kind" label="类型" width="110" />
          <el-table-column label="枚举值" min-width="180">
            <template #default="{ row }">{{ row.allowed_values.join(', ') || '动态' }}</template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="openDimension(row)">编辑</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="toolbar top-gap">
          <h3 class="section-title inline">指标视图</h3>
          <el-button size="small" type="primary" @click="openView()">新增视图</el-button>
        </div>
        <el-table :data="views" border size="small">
          <el-table-column prop="view_urn" label="视图 URN" min-width="220" />
          <el-table-column prop="display_name" label="显示名" min-width="130" />
          <el-table-column label="指标" min-width="260">
            <template #default="{ row }">
              <div v-for="urn in row.metrics" :key="urn" class="mono">{{ urn }}</div>
            </template>
          </el-table-column>
          <el-table-column label="维度" min-width="130">
            <template #default="{ row }">{{ row.dimensions.join(', ') }}</template>
          </el-table-column>
          <el-table-column label="可见 scope" min-width="140">
            <template #default="{ row }">{{ row.scopes.join(', ') }}</template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="openView(row)">编辑</el-button>
            </template>
          </el-table-column>
        </el-table>

        <el-dialog v-model="dimensionDialogOpen" :title="dimensionEditing ? '编辑维度' : '新增维度'" width="540px">
          <el-form label-position="top">
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="维度名">
                  <el-input v-model="dimensionForm.name" :disabled="dimensionEditing" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="显示名">
                  <el-input v-model="dimensionForm.display_name" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="所属实体">
                  <el-select v-model="dimensionForm.entity_type" :disabled="dimensionEditing" style="width: 100%">
                    <el-option label="order" value="order" />
                    <el-option label="device" value="device" />
                    <el-option label="*（通用）" value="*" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="类型">
                  <el-select v-model="dimensionForm.kind" :disabled="dimensionEditing" style="width: 100%">
                    <el-option label="categorical" value="categorical" />
                    <el-option label="time" value="time" />
                  </el-select>
                </el-form-item>
              </el-col>
            </el-row>
            <el-form-item label="来源字段">
              <el-input v-model="dimensionForm.source_field" :disabled="dimensionEditing" />
            </el-form-item>
            <el-form-item label="枚举值（逗号分隔，动态维度留空）">
              <el-input v-model="dimensionForm.allowedText" />
            </el-form-item>
            <el-form-item label="描述">
              <el-input v-model="dimensionForm.description" />
            </el-form-item>
          </el-form>
          <template #footer>
            <el-button @click="dimensionDialogOpen = false">取消</el-button>
            <el-button type="primary" :loading="dimensionSaving" @click="submitDimension">保存</el-button>
          </template>
        </el-dialog>

        <el-dialog v-model="viewDialogOpen" :title="viewEditing ? '编辑指标视图' : '新增指标视图'" width="640px">
          <el-alert
            v-if="viewEditing"
            title="展示配置可原地保存；指标/维度口径变更会拒绝原地覆盖，请使用“升版本保存”"
            type="info"
            :closable="false"
            class="notice"
          />
          <el-form label-position="top">
            <el-form-item label="视图 URN">
              <el-input v-model="viewForm.view_urn" :disabled="viewEditing" class="mono" />
            </el-form-item>
            <el-row :gutter="12">
              <el-col :span="12">
                <el-form-item label="显示名">
                  <el-input v-model="viewForm.display_name" />
                </el-form-item>
              </el-col>
              <el-col :span="12">
                <el-form-item label="可见 scope（逗号分隔）">
                  <el-input v-model="viewForm.scopesText" />
                </el-form-item>
              </el-col>
            </el-row>
            <el-form-item label="描述">
              <el-input v-model="viewForm.description" />
            </el-form-item>
            <el-form-item label="关联指标">
              <el-select v-model="viewForm.metrics" multiple style="width: 100%">
                <el-option v-for="urn in metricUrns" :key="urn" :label="urn" :value="urn" />
              </el-select>
            </el-form-item>
            <el-form-item label="关联维度">
              <el-select v-model="viewForm.dimensions" multiple style="width: 100%">
                <el-option
                  v-for="dimension in dimensions"
                  :key="dimension.name"
                  :label="`${dimension.name}（${dimension.display_name}）`"
                  :value="dimension.name"
                />
              </el-select>
            </el-form-item>
          </el-form>
          <template #footer>
            <el-button @click="viewDialogOpen = false">取消</el-button>
            <el-button v-if="viewEditing" :loading="viewSaving" @click="submitView('upsert')">保存展示配置</el-button>
            <el-button type="primary" :loading="viewSaving" @click="submitView(viewEditing ? 'version' : 'upsert')">
              {{ viewEditing ? '升版本保存' : '创建视图' }}
            </el-button>
          </template>
        </el-dialog>
      </el-tab-pane>

      <el-tab-pane label="语义编译与回放" name="compiler">
        <el-form label-position="top" class="compiler-form">
          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="自然语言查询">
                <el-input v-model="compilerQuery" placeholder="例如：按区域订单金额" />
              </el-form-item>
            </el-col>
            <el-col :span="7">
              <el-form-item label="as_of（ISO8601，可选）">
                <el-input v-model="compilerAsOf" placeholder="2026-12-15T00:00:00Z" />
              </el-form-item>
            </el-col>
            <el-col :span="5">
              <el-form-item label="显式维度（可选）">
                <el-input v-model="compilerDimensionsText" placeholder="region, day" />
              </el-form-item>
            </el-col>
          </el-row>
          <div class="actions">
            <el-button :loading="compileLoading" @click="submitCompile(false)">仅编译</el-button>
            <el-button type="primary" :loading="compileLoading" @click="submitCompile(true)">编译并执行</el-button>
          </div>
        </el-form>

        <el-alert
          v-if="compileError"
          :title="compileError"
          type="error"
          show-icon
          class="error-alert"
        />

        <template v-if="activePlan">
          <div class="plan-head">
            <el-tag type="success">{{ activePlan.metric_urn }}</el-tag>
            <el-tag type="info">动作 {{ activePlan.action.operation }}</el-tag>
            <el-tag type="info">本体 {{ activePlan.ontology_version }}</el-tag>
            <span class="mono plan-id">{{ activePlan.plan_id }}</span>
          </div>
          <el-row :gutter="16">
            <el-col :span="12">
              <el-card shadow="never" class="plan-card">
                <template #header>意图计划</template>
                <div class="kv"><span>实体</span><span class="mono">{{ activePlan.entity_type }}</span></div>
                <div class="kv"><span>维度</span><span class="mono">{{ activePlan.dimensions.join(', ') || '—' }}</span></div>
                <div class="kv"><span>过滤</span><span class="mono">{{ activePlan.filters.map((item) => `${item.dimension}=${item.value}`).join(', ') || '—' }}</span></div>
                <div class="kv"><span>join 路径</span><span class="mono">{{ activePlan.join_path.map((item) => item.relation).join(' → ') || '—' }}</span></div>
                <div class="kv"><span>视图</span><span class="mono">{{ activePlan.views.join(', ') || '—' }}</span></div>
                <div class="kv"><span>plan_hash</span><span class="mono">{{ activePlan.plan_hash.slice(0, 16) }}</span></div>
                <div class="validation-row">
                  <el-tag
                    v-for="item in activePlan.validations"
                    :key="item.rule_id"
                    :type="item.passed ? 'success' : 'danger'"
                    class="tag-gap"
                  >
                    {{ item.rule_id }}: {{ item.passed ? '通过' : '失败' }}
                  </el-tag>
                </div>
              </el-card>
            </el-col>
            <el-col :span="12">
              <el-card shadow="never" class="plan-card">
                <template #header>解释与 AST</template>
                <ul class="explain-list">
                  <li v-for="(line, index) in activePlan.explanation" :key="index">{{ line }}</li>
                </ul>
                <pre class="json-block small">{{ pretty(activePlan.ast) }}</pre>
              </el-card>
            </el-col>
          </el-row>

          <template v-if="queryResult">
            <el-alert
              v-if="queryResult.masked_columns.length"
              :title="`已应用列脱敏：${queryResult.masked_columns.join(', ')}`"
              type="warning"
              :closable="false"
              class="notice"
            />
            <el-table :data="queryResult.result" border size="small" class="section-table">
              <el-table-column label="分组">
                <template #default="{ row }">{{ formatGroup(row.group) }}</template>
              </el-table-column>
              <el-table-column prop="value" label="聚合值" width="160" />
              <el-table-column label="证据事件" min-width="280">
                <template #default="{ row }">
                  <span class="mono">{{ row.event_ids.join(', ') }}</span>
                </template>
              </el-table-column>
            </el-table>
            <p class="hint">provenance: {{ queryResult.provenance_ids.join(', ') || '—' }}</p>
          </template>
        </template>

        <h3 class="section-title">已持久化语义计划</h3>
        <el-table :data="plans" border size="small">
          <el-table-column prop="plan_id" label="计划 ID" min-width="190" />
          <el-table-column prop="query" label="查询" min-width="170" />
          <el-table-column prop="metric_urn" label="指标" min-width="210" />
          <el-table-column label="执行次数" width="90">
            <template #default="{ row }">{{ row.executions.length }}</template>
          </el-table-column>
          <el-table-column prop="created_at" label="创建时间" min-width="190" />
          <el-table-column label="操作" width="180">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="selectPlan(row)">查看</el-button>
              <el-button size="small" text type="success" @click="replayPlan(row.plan_id)">回放</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>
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
.error-alert, .notice { margin-bottom: 16px; }
.mono { font-family: var(--uc-mono); font-size: 12px; }
.caliber { color: var(--uc-muted); }
.drawer-subtitle { margin: 0 0 12px; color: var(--uc-muted); }
.lineage-column { color: var(--uc-muted); }
.hint { color: var(--uc-muted); font-size: 12px; }
.toolbar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.top-gap { margin-top: 24px; }
.summary { display: flex; align-items: center; gap: 12px; }
.summary-text { color: var(--uc-muted); font-size: 13px; }
.section-title { font-size: 15px; margin: 22px 0 10px; }
.section-title.inline { margin: 0; }
.section-table { margin-bottom: 8px; }
.tag-gap { margin: 0 6px 6px 0; }
.entity-card { margin-bottom: 12px; }
.entity-head { display: flex; gap: 12px; align-items: baseline; margin-bottom: 10px; }
.add-button { margin-top: 10px; }
.add-row { display: flex; gap: 8px; margin-top: 10px; }
.stack-input { margin-top: 6px; }
.json-block {
  background: #0f172a; color: #e2e8f0; padding: 12px; border-radius: 6px;
  font-family: var(--uc-mono); font-size: 12px; overflow: auto; max-height: 420px;
  white-space: pre-wrap; word-break: break-all;
}
.json-block.small { max-height: 240px; margin: 10px 0 0; }
.compiler-form { margin-bottom: 12px; }
.plan-head { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
.plan-id { color: var(--uc-muted); }
.plan-card { margin-bottom: 14px; }
.kv { display: flex; justify-content: space-between; gap: 12px; padding: 4px 0; font-size: 13px; }
.validation-row { margin-top: 10px; }
.explain-list { margin: 0 0 8px; padding-left: 18px; font-size: 12px; color: var(--uc-muted); }
</style>
