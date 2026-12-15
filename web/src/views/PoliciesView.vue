<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  getDataPolicies, getPolicies, updateDataPolicies, updatePolicies,
  type ScopePolicy,
} from '../api/client'

interface PolicyRow {
  scope: string
  viewsText: string
}

const rows = ref<PolicyRow[]>([])
const original = ref<Record<string, string[]>>({})
const isLoading = ref(false)
const isSaving = ref(false)
const errorMessage = ref('')
const activeTab = ref('views')
const dataPolicyText = ref('{}')
const dataPolicyOriginal = ref('{}')
const dataLoading = ref(false)
const dataSaving = ref(false)
const dataError = ref('')
const dataDirty = computed(() => dataPolicyText.value !== dataPolicyOriginal.value)

function parseViews(text: string): string[] {
  return text
    .split(/[,，\n]/)
    .map((view) => view.trim())
    .filter(Boolean)
}

function toPayload(): Record<string, string[]> {
  return Object.fromEntries(
    rows.value.map((row) => [row.scope.trim(), parseViews(row.viewsText)]),
  )
}

const isDirty = computed(() =>
  JSON.stringify(toPayload()) !== JSON.stringify(original.value),
)

function addRow(): void {
  rows.value.push({ scope: '', viewsText: '' })
}

function removeRow(index: number): void {
  rows.value.splice(index, 1)
}

function validate(): string | null {
  if (!rows.value.length) return '至少保留一条策略'
  const scopes = new Set<string>()
  for (const row of rows.value) {
    const scope = row.scope.trim()
    if (!scope) return '身份 scope 不能为空'
    if (scopes.has(scope)) return `身份 scope 重复: ${scope}`
    scopes.add(scope)
    if (!parseViews(row.viewsText).length) {
      return `scope ${scope} 至少需要配置一个可见视图`
    }
  }
  return null
}

async function load(): Promise<void> {
  isLoading.value = true
  try {
    const policies = await getPolicies()
    original.value = policies
    rows.value = Object.entries(policies).map(([scope, views]) => ({
      scope,
      viewsText: views.join(', '),
    }))
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载策略失败'
  } finally {
    isLoading.value = false
  }
}

async function save(): Promise<void> {
  const problem = validate()
  if (problem) {
    ElMessage.warning(problem)
    return
  }
  isSaving.value = true
  try {
    const saved = await updatePolicies(toPayload())
    original.value = saved
    rows.value = Object.entries(saved).map(([scope, views]) => ({
      scope,
      viewsText: views.join(', '),
    }))
    ElMessage.success('策略已保存并写回配置文件')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存失败')
  } finally {
    isSaving.value = false
  }
}

async function loadDataPolicies(): Promise<void> {
  dataLoading.value = true
  try {
    const document = await getDataPolicies()
    const text = JSON.stringify(document.policies, null, 2)
    dataPolicyText.value = text
    dataPolicyOriginal.value = text
    dataError.value = ''
  } catch (error) {
    dataError.value = error instanceof Error ? error.message : '加载数据策略失败'
  } finally {
    dataLoading.value = false
  }
}

async function saveDataPolicies(): Promise<void> {
  let policies: Record<string, ScopePolicy>
  try {
    policies = JSON.parse(dataPolicyText.value) as Record<string, ScopePolicy>
  } catch {
    ElMessage.warning('数据策略必须是合法 JSON')
    return
  }
  if (typeof policies !== 'object' || policies === null || Array.isArray(policies)) {
    ElMessage.warning('数据策略顶层必须是 scope → 策略的对象')
    return
  }
  dataSaving.value = true
  try {
    await updateDataPolicies(policies)
    await loadDataPolicies()
    ElMessage.success('数据策略已保存并即时生效')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存失败')
  } finally {
    dataSaving.value = false
  }
}

onMounted(() => {
  void load()
  void loadDataPolicies()
})
</script>

<template>
  <div class="policies-page uc-page">
    <header class="page-head">
      <div>
        <h1>权限策略</h1>
        <p>配置 identity scope 可见的语义视图，保存后写回 config/policies.yaml</p>
      </div>
      <div class="actions">
        <el-button @click="load">重新加载</el-button>
        <el-button
          type="primary"
          :disabled="!isDirty"
          :loading="isSaving"
          @click="save"
        >
          保存策略
        </el-button>
      </div>
    </header>

    <el-tabs v-model="activeTab">
      <el-tab-pane label="视图策略" name="views">
    <el-alert
      v-if="errorMessage"
      :title="errorMessage"
      type="error"
      show-icon
      class="error-alert"
    />

    <el-table :data="rows" v-loading="isLoading" border>
      <el-table-column label="身份 scope" min-width="220">
        <template #default="{ row }">
          <el-input v-model="row.scope" placeholder="例如 sales:read" />
        </template>
      </el-table-column>
      <el-table-column label="可见语义视图（逗号分隔）" min-width="420">
        <template #default="{ row }">
          <el-input v-model="row.viewsText" placeholder="例如 urn:metric:order_count:v1, video:*" />
        </template>
      </el-table-column>
      <el-table-column label="操作" width="100" fixed="right">
        <template #default="{ $index }">
          <el-button size="small" text type="danger" @click="removeRow($index)">
            删除
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <div class="table-actions">
      <el-button @click="addRow">新增策略行</el-button>
      <span v-if="!isDirty" class="hint">当前无未保存更改</span>
      <span v-else class="hint dirty">有未保存更改</span>
    </div>
      </el-tab-pane>

      <el-tab-pane label="运行时数据策略" name="data">
        <p class="section-desc">
          按 identity scope 配置行过滤（rows）与列拒绝/脱敏（columns），保存后运行时即时生效
        </p>
        <el-alert
          v-if="dataError"
          :title="dataError"
          type="error"
          show-icon
          class="error-alert"
        />
        <div v-loading="dataLoading">
          <el-input
            v-model="dataPolicyText"
            type="textarea"
            :rows="16"
            class="policy-editor"
            spellcheck="false"
          />
        </div>
        <div class="table-actions">
          <el-button @click="loadDataPolicies">重新加载</el-button>
          <el-button
            type="primary"
            :disabled="!dataDirty"
            :loading="dataSaving"
            @click="saveDataPolicies"
          >
            保存数据策略
          </el-button>
          <span class="hint">JSON 结构：scope → rows / columns（deny、mask）</span>
        </div>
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
.error-alert { margin-bottom: 16px; }
.table-actions {
  display: flex; align-items: center; gap: 14px; margin-top: 16px;
}
.hint { color: var(--uc-muted); font-size: 12px; }
.hint.dirty { color: var(--uc-amber); }
.section-desc { margin: 0 0 14px; color: var(--uc-muted); font-size: 13px; }
.policy-editor :deep(textarea) { font-family: var(--uc-mono); font-size: 12px; }
</style>
