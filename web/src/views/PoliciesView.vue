<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  getDataPolicies, getPolicies, issueOboToken, updateDataPolicies, updatePolicies,
  type OboIssuanceResult, type ScopePolicy,
} from '../api/client'

interface PolicyRow {
  scope: string
  viewsText: string
}

interface RowRuleDraft {
  field: string
  allowedText: string
}

interface ColumnRuleDraft {
  assetRef: string
  denyText: string
  maskText: string
}

interface DataPolicyDraft {
  scope: string
  rows: RowRuleDraft[]
  columns: ColumnRuleDraft[]
  denyTagsText: string
  requireTagsText: string
}

const rows = ref<PolicyRow[]>([])
const original = ref<Record<string, string[]>>({})
const isLoading = ref(false)
const isSaving = ref(false)
const errorMessage = ref('')
const activeTab = ref('views')

const dataPolicies = ref<DataPolicyDraft[]>([])
const dataOriginal = ref('[]')
const dataLoading = ref(false)
const dataSaving = ref(false)
const dataError = ref('')

const oboSubject = ref('')
const oboScopesText = ref('')
const oboLoading = ref(false)
const oboError = ref('')
const oboResult = ref<OboIssuanceResult | null>(null)

function parseList(text: string): string[] {
  return text
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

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

function emptyDraft(): DataPolicyDraft {
  return {
    scope: '', rows: [], columns: [], denyTagsText: '', requireTagsText: '',
  }
}

function addDataScope(): void {
  dataPolicies.value.push(emptyDraft())
}

function removeDataScope(index: number): void {
  dataPolicies.value.splice(index, 1)
}

function addRowRule(draft: DataPolicyDraft): void {
  draft.rows.push({ field: '', allowedText: '' })
}

function removeRowRule(draft: DataPolicyDraft, index: number): void {
  draft.rows.splice(index, 1)
}

function addColumnRule(draft: DataPolicyDraft): void {
  draft.columns.push({ assetRef: '', denyText: '', maskText: '' })
}

function removeColumnRule(draft: DataPolicyDraft, index: number): void {
  draft.columns.splice(index, 1)
}

function toDataPolicyPayload(): Record<string, ScopePolicy> {
  const payload: Record<string, ScopePolicy> = {}
  for (const draft of dataPolicies.value) {
    const scope = draft.scope.trim()
    const columns: ScopePolicy['columns'] = {}
    for (const column of draft.columns) {
      const assetRef = column.assetRef.trim()
      if (!assetRef) continue
      columns[assetRef] = {
        deny: parseList(column.denyText),
        mask: parseList(column.maskText),
      }
    }
    payload[scope] = {
      rows: draft.rows
        .filter((rule) => rule.field.trim() || rule.allowedText.trim())
        .map((rule) => ({
          field: rule.field.trim(),
          allowed_values: parseList(rule.allowedText),
        })),
      columns,
      deny_tags: parseList(draft.denyTagsText),
      require_tags: parseList(draft.requireTagsText),
    }
  }
  return payload
}

const dataDirty = computed(() =>
  JSON.stringify(toDataPolicyPayload()) !== dataOriginal.value,
)

function validateDataPolicies(): string | null {
  const scopes = new Set<string>()
  for (const draft of dataPolicies.value) {
    const scope = draft.scope.trim()
    if (!scope) return '数据策略 scope 不能为空'
    if (scopes.has(scope)) return `数据策略 scope 重复: ${scope}`
    scopes.add(scope)
    for (const rule of draft.rows) {
      const field = rule.field.trim()
      if (!field) return `scope ${scope} 的行规则字段不能为空`
      if (!parseList(rule.allowedText).length) {
        return `scope ${scope} 的行规则 ${field} 至少需要一个允许值`
      }
    }
    for (const column of draft.columns) {
      if (!column.assetRef.trim()) return `scope ${scope} 的列规则资产引用不能为空`
    }
  }
  return null
}

async function loadDataPolicies(): Promise<void> {
  dataLoading.value = true
  try {
    const document = await getDataPolicies()
    dataPolicies.value = Object.entries(document.policies).map(([scope, policy]) => ({
      scope,
      rows: (policy.rows ?? []).map((rule) => ({
        field: rule.field,
        allowedText: rule.allowed_values.join(', '),
      })),
      columns: Object.entries(policy.columns ?? {}).map(([assetRef, rule]) => ({
        assetRef,
        denyText: (rule.deny ?? []).join(', '),
        maskText: (rule.mask ?? []).join(', '),
      })),
      denyTagsText: (policy.deny_tags ?? []).join(', '),
      requireTagsText: (policy.require_tags ?? []).join(', '),
    }))
    dataOriginal.value = JSON.stringify(toDataPolicyPayload())
    dataError.value = ''
  } catch (error) {
    dataError.value = error instanceof Error ? error.message : '加载数据策略失败'
  } finally {
    dataLoading.value = false
  }
}

async function saveDataPolicies(): Promise<void> {
  const problem = validateDataPolicies()
  if (problem) {
    ElMessage.warning(problem)
    return
  }
  dataSaving.value = true
  try {
    await updateDataPolicies(toDataPolicyPayload())
    await loadDataPolicies()
    ElMessage.success('数据策略已保存并即时生效')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存失败')
  } finally {
    dataSaving.value = false
  }
}

async function issueObo(): Promise<void> {
  const subject = oboSubject.value.trim()
  const scopes = parseList(oboScopesText.value)
  if (!subject || !scopes.length) {
    ElMessage.warning('被代理人 subject 与收窄后的 scopes 必填')
    return
  }
  oboLoading.value = true
  oboError.value = ''
  oboResult.value = null
  try {
    oboResult.value = await issueOboToken({ subject, scopes })
    ElMessage.success('OBO 令牌已签发')
  } catch (error) {
    oboError.value = error instanceof Error ? error.message : 'OBO 签发失败'
  } finally {
    oboLoading.value = false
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
          按 identity scope 配置行过滤（rows）、列拒绝/脱敏（columns）与资产标签规则（deny_tags / require_tags），保存后运行时即时生效
        </p>
        <el-alert
          v-if="dataError"
          :title="dataError"
          type="error"
          show-icon
          class="error-alert"
        />
        <div v-loading="dataLoading" class="policy-cards">
          <section v-for="(draft, scopeIndex) in dataPolicies" :key="scopeIndex" class="policy-card">
            <div class="card-head">
              <el-input v-model="draft.scope" placeholder="identity scope，例如 sales:read" class="scope-input" />
              <el-button size="small" text type="danger" @click="removeDataScope(scopeIndex)">
                删除策略
              </el-button>
            </div>

            <div class="rule-block">
              <div class="rule-title">行过滤 rules（field → allowed_values）</div>
              <div v-for="(rule, ruleIndex) in draft.rows" :key="ruleIndex" class="rule-row">
                <el-input v-model="rule.field" placeholder="字段，例如 region" class="rule-field" />
                <el-input v-model="rule.allowedText" placeholder="允许值，逗号分隔，例如 华东区" />
                <el-button size="small" text type="danger" @click="removeRowRule(draft, ruleIndex)">
                  删除
                </el-button>
              </div>
              <el-button size="small" @click="addRowRule(draft)">新增行规则</el-button>
            </div>

            <div class="rule-block">
              <div class="rule-title">列策略 columns（资产 → deny / mask）</div>
              <div v-for="(column, columnIndex) in draft.columns" :key="columnIndex" class="rule-row">
                <el-input v-model="column.assetRef" placeholder="资产全名，例如 analytics.sales.orders" class="rule-field" />
                <el-input v-model="column.denyText" placeholder="拒绝列，逗号分隔" />
                <el-input v-model="column.maskText" placeholder="脱敏列，逗号分隔" />
                <el-button size="small" text type="danger" @click="removeColumnRule(draft, columnIndex)">
                  删除
                </el-button>
              </div>
              <el-button size="small" @click="addColumnRule(draft)">新增列策略</el-button>
            </div>

            <div class="rule-block tags-block">
              <div class="tag-field">
                <span class="rule-title">拒绝标签 deny_tags</span>
                <el-input v-model="draft.denyTagsText" placeholder="命中任一标签即拒绝，逗号分隔，例如 pii" />
              </div>
              <div class="tag-field">
                <span class="rule-title">必需标签 require_tags</span>
                <el-input v-model="draft.requireTagsText" placeholder="资产须全部具备，逗号分隔，例如 approved" />
              </div>
            </div>
          </section>
          <el-empty v-if="!dataLoading && !dataPolicies.length" description="暂无运行时数据策略" />
        </div>
        <div class="table-actions">
          <el-button @click="addDataScope">新增 scope 策略</el-button>
          <el-button @click="loadDataPolicies">重新加载</el-button>
          <el-button
            type="primary"
            :disabled="!dataDirty"
            :loading="dataSaving"
            @click="saveDataPolicies"
          >
            保存数据策略
          </el-button>
          <span v-if="dataDirty" class="hint dirty">有未保存更改</span>
        </div>
      </el-tab-pane>

      <el-tab-pane label="OBO 签发" name="obo">
        <p class="section-desc">
          以当前登录管理员为 actor 签发 On-Behalf-Of 令牌；被代理人 scope 只能收窄，不能提权或跨租户
        </p>
        <el-alert
          v-if="oboError"
          :title="oboError"
          type="error"
          show-icon
          class="error-alert"
        />
        <el-form label-position="top" class="obo-form">
          <el-form-item label="被代理人 subject">
            <el-input v-model="oboSubject" placeholder="例如 user-sales-01" />
          </el-form-item>
          <el-form-item label="被代理人 scopes（逗号分隔）">
            <el-input v-model="oboScopesText" placeholder="例如 sales:read" />
          </el-form-item>
          <el-button type="primary" :loading="oboLoading" @click="issueObo">签发 OBO 令牌</el-button>
        </el-form>
        <div v-if="oboResult" class="obo-result">
          <dl class="result-list">
            <div><dt>被代理人</dt><dd>{{ oboResult.on_behalf_of.subject }} / {{ oboResult.on_behalf_of.tenant }}</dd></div>
            <div><dt>有效 scopes</dt><dd>{{ oboResult.effective_scopes.join(', ') || '—' }}</dd></div>
            <div><dt>有效期（秒）</dt><dd>{{ oboResult.expires_in }}</dd></div>
          </dl>
          <p class="rule-title">Access Token</p>
          <el-input
            :model-value="oboResult.access_token"
            type="textarea"
            :rows="4"
            readonly
            class="token-output"
          />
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
.policy-cards { display: flex; flex-direction: column; gap: 14px; }
.policy-card {
  border: 1px solid var(--uc-line); border-radius: 8px; padding: 14px;
}
.card-head { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.scope-input { max-width: 280px; }
.rule-block { margin-top: 12px; }
.rule-title { display: block; margin-bottom: 6px; color: var(--uc-muted); font-size: 12px; }
.rule-row { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.rule-field { max-width: 300px; }
.tags-block { display: flex; gap: 16px; flex-wrap: wrap; }
.tag-field { flex: 1; min-width: 240px; }
.obo-form { max-width: 520px; }
.obo-result { margin-top: 18px; max-width: 720px; }
.result-list { display: flex; gap: 24px; margin: 0 0 12px; }
.result-list dt { color: var(--uc-muted); font-size: 12px; }
.result-list dd { margin: 4px 0 0; }
.token-output :deep(textarea) { font-family: var(--uc-mono); font-size: 12px; }
</style>
