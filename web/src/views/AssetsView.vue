<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  createAsset, getAssetNamespaceScopes, getAssets, syncAssetMirror,
  updateAssetNamespaceScopes, updateAssetScopes,
  type AssetCreatePayload, type AssetRow,
} from '../api/client'

interface NamespaceDraft {
  namespace: string
  scopesText: string
}

const assets = ref<AssetRow[]>([])
const isLoading = ref(false)
const errorMessage = ref('')
const keyword = ref('')
const createOpen = ref(false)
const isCreating = ref(false)
const scopesOpen = ref(false)
const isSavingScopes = ref(false)
const syncingName = ref('')
const editing = ref<AssetRow | null>(null)
const scopesText = ref('')
const form = ref<AssetCreatePayload>({
  namespace: '', kind: 'table', owner: '', source_ref: '',
})

const nsOpen = ref(false)
const nsLoading = ref(false)
const nsRows = ref<NamespaceDraft[]>([])
const nsSaving = ref('')

const filtered = computed(() => {
  const term = keyword.value.trim().toLowerCase()
  return term
    ? assets.value.filter((asset) =>
        asset.full_name.toLowerCase().includes(term) || asset.owner.toLowerCase().includes(term))
    : assets.value
})

function parseList(text: string): string[] {
  return text.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
}

function mirrorLabel(status: AssetRow['mirror_status']): string {
  if (status === 'mirrored') return '已镜像'
  if (status === 'pending') return '待同步'
  if (status === 'failed') return '同步失败'
  return '—'
}

function mirrorTagType(status: AssetRow['mirror_status']): 'success' | 'info' | 'danger' | 'warning' {
  if (status === 'mirrored') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'pending') return 'warning'
  return 'info'
}

async function load(): Promise<void> {
  isLoading.value = true
  try {
    assets.value = await getAssets()
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载资产失败'
  } finally {
    isLoading.value = false
  }
}

function openCreate(): void {
  form.value = { namespace: '', kind: 'table', owner: '', source_ref: '' }
  createOpen.value = true
}

async function submit(): Promise<void> {
  const namespace = form.value.namespace.trim()
  if (!namespace || !form.value.owner.trim()) {
    ElMessage.warning('命名空间和负责人必填')
    return
  }
  if (form.value.kind === 'external' && !(form.value.source_ref ?? '').trim()) {
    ElMessage.warning('external 资产必须填写镜像源 source_ref')
    return
  }
  isCreating.value = true
  try {
    await createAsset({
      namespace,
      kind: form.value.kind,
      owner: form.value.owner.trim(),
      source_ref: form.value.kind === 'external' ? (form.value.source_ref ?? '').trim() : '',
    })
    createOpen.value = false
    ElMessage.success('资产已登记')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '登记失败')
  } finally {
    isCreating.value = false
  }
}

function openScopes(row: AssetRow): void {
  editing.value = row
  scopesText.value = row.scopes.join(', ')
  scopesOpen.value = true
}

async function saveScopes(): Promise<void> {
  if (!editing.value) return
  isSavingScopes.value = true
  try {
    await updateAssetScopes(editing.value.full_name, parseList(scopesText.value))
    scopesOpen.value = false
    ElMessage.success('资产可见 scope 已更新')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '更新失败')
  } finally {
    isSavingScopes.value = false
  }
}

async function syncMirror(row: AssetRow): Promise<void> {
  syncingName.value = row.full_name
  try {
    await syncAssetMirror(row.full_name)
    ElMessage.success('镜像同步完成')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '镜像同步失败')
  } finally {
    syncingName.value = ''
    await load()
  }
}

async function openNamespaceScopes(): Promise<void> {
  nsOpen.value = true
  nsLoading.value = true
  try {
    const rows = await getAssetNamespaceScopes()
    nsRows.value = rows.map((row) => ({
      namespace: row.namespace,
      scopesText: row.scopes.join(', '),
    }))
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '加载命名空间 scope 失败')
  } finally {
    nsLoading.value = false
  }
}

function addNamespaceRow(): void {
  nsRows.value.push({ namespace: '', scopesText: '' })
}

async function saveNamespaceRow(row: NamespaceDraft): Promise<void> {
  const namespace = row.namespace.trim()
  if (!namespace) {
    ElMessage.warning('命名空间不能为空')
    return
  }
  nsSaving.value = namespace
  try {
    const saved = await updateAssetNamespaceScopes(namespace, parseList(row.scopesText))
    row.namespace = saved.namespace
    row.scopesText = saved.scopes.join(', ')
    ElMessage.success('命名空间默认 scope 已更新')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '更新失败')
  } finally {
    nsSaving.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="assets-page uc-page">
    <header class="page-head">
      <div>
        <h1>统一资产目录</h1>
        <p>登记资产并配置运行时可见 scope；未登记资产默认拒绝，external 资产维护镜像状态</p>
      </div>
      <div class="actions">
        <el-input v-model="keyword" clearable placeholder="搜索资产" class="filter" />
        <el-button @click="openNamespaceScopes">命名空间 ACL</el-button>
        <el-button @click="load">刷新</el-button>
        <el-button type="primary" @click="openCreate">登记资产</el-button>
      </div>
    </header>

    <el-alert
      v-if="errorMessage"
      :title="errorMessage"
      type="error"
      show-icon
      class="error-alert"
    />

    <el-table :data="filtered" v-loading="isLoading" border>
      <el-table-column prop="full_name" label="资产全名" min-width="260" />
      <el-table-column prop="kind" label="类型" width="110" />
      <el-table-column prop="owner" label="负责人" width="150" />
      <el-table-column label="字段数" width="90">
        <template #default="{ row }">{{ Object.keys(row.fields).length }}</template>
      </el-table-column>
      <el-table-column label="可见 scope" min-width="200">
        <template #default="{ row }">
          <el-tag v-for="scope in row.scopes" :key="scope" size="small" class="tag">
            {{ scope }}
          </el-tag>
          <span v-if="!row.scopes.length" class="hint">继承命名空间</span>
        </template>
      </el-table-column>
      <el-table-column label="镜像状态" width="130">
        <template #default="{ row }">
          <template v-if="row.kind === 'external'">
            <el-tag size="small" :type="mirrorTagType(row.mirror_status)">
              {{ mirrorLabel(row.mirror_status) }}
            </el-tag>
            <div v-if="row.mirrored_at" class="hint">{{ row.mirrored_at.slice(0, 19).replace('T', ' ') }}</div>
          </template>
          <span v-else class="hint">—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="230" fixed="right">
        <template #default="{ row }">
          <el-button size="small" text type="primary" @click="openScopes(row)">
            配置 scope
          </el-button>
          <el-button
            v-if="row.kind === 'external'"
            size="small"
            text
            :loading="syncingName === row.full_name"
            @click="syncMirror(row)"
          >
            同步镜像
          </el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-empty v-if="!isLoading && !filtered.length" description="暂无资产" />

    <el-dialog v-model="createOpen" title="登记资产" width="520px">
      <el-form label-position="top">
        <el-form-item label="命名空间（catalog.schema.table）">
          <el-input v-model="form.namespace" placeholder="例如 analytics.sales.orders" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="form.kind" class="full">
            <el-option label="table" value="table" />
            <el-option label="volume" value="volume" />
            <el-option label="model" value="model" />
            <el-option label="external" value="external" />
          </el-select>
        </el-form-item>
        <el-form-item label="负责人">
          <el-input v-model="form.owner" placeholder="例如 data-team" />
        </el-form-item>
        <el-form-item v-if="form.kind === 'external'" label="镜像源 source_ref（需先在数据源注册表登记同 id 数据源）">
          <el-input v-model="form.source_ref" placeholder="注册数据源 id，例如 kafka:orders" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createOpen = false">取消</el-button>
        <el-button type="primary" :loading="isCreating" @click="submit">登记</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="scopesOpen" title="配置资产可见 scope" width="520px">
      <p class="hint mono">{{ editing?.full_name }}</p>
      <el-alert
        title="留空表示继承 catalog / catalog.schema 层级的默认 scope"
        type="info"
        :closable="false"
        class="notice"
      />
      <el-input
        v-model="scopesText"
        type="textarea"
        :rows="3"
        placeholder="例如 finance:read, sales:read"
      />
      <template #footer>
        <el-button @click="scopesOpen = false">取消</el-button>
        <el-button type="primary" :loading="isSavingScopes" @click="saveScopes">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="nsOpen" title="命名空间级 ACL 默认 scope" width="680px">
      <el-alert
        title="catalog 与 catalog.schema 层级默认 scope 会被未显式配置 scope 的资产继承"
        type="info"
        :closable="false"
        class="notice"
      />
      <div v-loading="nsLoading">
        <el-table :data="nsRows" border>
          <el-table-column label="命名空间（catalog 或 catalog.schema）" min-width="200">
            <template #default="{ row }">
              <el-input v-model="row.namespace" placeholder="例如 analytics.sales" />
            </template>
          </el-table-column>
          <el-table-column label="默认 scope（逗号分隔）" min-width="220">
            <template #default="{ row }">
              <el-input v-model="row.scopesText" placeholder="例如 sales:read, finance:read" />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="100">
            <template #default="{ row }">
              <el-button
                size="small"
                type="primary"
                text
                :loading="nsSaving === row.namespace.trim()"
                @click="saveNamespaceRow(row)"
              >
                保存
              </el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-if="!nsLoading && !nsRows.length" description="暂无命名空间默认 scope" />
      </div>
      <template #footer>
        <el-button @click="addNamespaceRow">新增命名空间</el-button>
        <el-button @click="nsOpen = false">关闭</el-button>
      </template>
    </el-dialog>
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
.filter { width: 200px; }
.error-alert, .notice { margin-bottom: 16px; }
.tag { margin-right: 6px; }
.hint { color: var(--uc-muted); font-size: 12px; }
.mono { font-family: var(--uc-mono); }
.full { width: 100%; }
</style>
