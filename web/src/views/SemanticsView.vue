<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  getMetricLineage, getMetrics, updateMetric,
  type MetricDefinition, type MetricEditablePatch, type MetricLineage,
} from '../api/client'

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

async function load(): Promise<void> {
  isLoading.value = true
  try {
    metrics.value = await getMetrics()
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载指标失败'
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
  const aliases = form.value.aliasesText
    .split(/[,，\n]/)
    .map((alias) => alias.trim())
    .filter(Boolean)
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
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存失败')
  } finally {
    isSaving.value = false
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
    ElMessage.error(error instanceof Error ? error.message : '加载血缘失败')
  } finally {
    lineageLoading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="semantics-page uc-page">
    <header class="page-head">
      <div>
        <h1>语义层定义</h1>
        <p>编辑指标展示配置；口径字段只读，变更口径需升 metric_urn 版本新增指标</p>
      </div>
      <div class="actions">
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

    <el-table :data="metrics" v-loading="isLoading" border>
      <el-table-column prop="metric_urn" label="指标 URN" min-width="250" />
      <el-table-column prop="display_name" label="显示名" min-width="140" />
      <el-table-column prop="entity_type" label="实体" width="120" />
      <el-table-column prop="aggregation" label="聚合方式" width="110" />
      <el-table-column label="置信度" width="100">
        <template #default="{ row }">{{ row.confidence.toFixed(2) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="180" fixed="right">
        <template #default="{ row }">
          <el-button size="small" text type="primary" @click="openEdit(row)">编辑</el-button>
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
          <el-empty
            v-if="!lineage.mappings.length"
            description="该指标暂无字段映射"
          />
        </template>
        <el-empty v-else-if="!lineageLoading" description="暂无血缘数据" />
      </div>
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
.error-alert, .notice { margin-bottom: 16px; }
.mono { font-family: var(--uc-mono); font-size: 12px; }
.caliber { color: var(--uc-muted); }
.drawer-subtitle { margin: 0 0 12px; color: var(--uc-muted); }
.lineage-column { color: var(--uc-muted); }
.hint { color: var(--uc-muted); font-size: 12px; }
</style>
