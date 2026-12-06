<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  createSource, deleteSource, getJson, reconnectSource, updateSource, type SourceRow,
} from '../api/client'

const sources = ref<SourceRow[]>([])
const errorMessage = ref('')
const isLoading = ref(false)
const dialogOpen = ref(false)
const dialogMode = ref<'create' | 'edit'>('create')
const editingId = ref('')
const form = ref({ id: '', type: 'business_system', health: 'unknown' })

async function load(): Promise<void> {
  isLoading.value = true
  try {
    sources.value = await getJson<SourceRow[]>('/sources')
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载失败'
  } finally {
    isLoading.value = false
  }
}

function openCreate(): void {
  dialogMode.value = 'create'
  editingId.value = ''
  form.value = { id: '', type: 'business_system', health: 'unknown' }
  dialogOpen.value = true
}

function openEdit(row: SourceRow): void {
  dialogMode.value = 'edit'
  editingId.value = row.id
  form.value = { id: row.id, type: row.type, health: row.health }
  dialogOpen.value = true
}

async function submitDialog(): Promise<void> {
  if (!form.value.id.trim()) {
    ElMessage.warning('请输入数据源 ID')
    return
  }
  try {
    if (dialogMode.value === 'create') {
      await createSource({
        id: form.value.id.trim(), type: form.value.type, health: form.value.health,
      })
      ElMessage.success('数据源已创建')
    } else {
      await updateSource(editingId.value, {
        type: form.value.type, health: form.value.health,
      })
      ElMessage.success('数据源已更新')
    }
    dialogOpen.value = false
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存失败')
  }
}

async function remove(row: SourceRow): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除数据源 ${row.id}？`, '删除数据源', {
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await deleteSource(row.id)
    ElMessage.success('数据源已删除')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  }
}

async function reconnect(row: SourceRow): Promise<void> {
  try {
    const updated = await reconnectSource(row.id)
    row.health = updated.health
    ElMessage.success('重连检查已完成')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '重连失败')
  }
}

onMounted(load)
</script>

<template>
  <div class="sources-page uc-page">
    <header class="page-head">
      <div>
        <h1>数据源管理</h1>
        <p>登记业务、视频与轨迹数据源，并查看最近健康状态</p>
      </div>
      <div class="actions">
        <el-button @click="load">刷新</el-button>
        <el-button type="primary" @click="openCreate">新增数据源</el-button>
      </div>
    </header>

    <el-alert
      v-if="errorMessage"
      :title="errorMessage"
      type="error"
      show-icon
      class="error-alert"
    />

    <el-table :data="sources" v-loading="isLoading" border>
      <el-table-column prop="id" label="数据源 ID" min-width="220" />
      <el-table-column prop="type" label="类型" width="180" />
      <el-table-column label="健康状态" width="140">
        <template #default="{ row }">
          <span :class="['health', row.health]">{{ row.health }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="240" fixed="right">
        <template #default="{ row }">
          <el-button size="small" text type="primary" @click="reconnect(row)">重连</el-button>
          <el-button size="small" text @click="openEdit(row)">编辑</el-button>
          <el-button size="small" text type="danger" @click="remove(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog
      v-model="dialogOpen"
      :title="dialogMode === 'create' ? '新增数据源' : '编辑数据源'"
      width="460px"
    >
      <el-form label-position="top">
        <el-form-item label="数据源 ID">
          <el-input v-model="form.id" :disabled="dialogMode === 'edit'"
            placeholder="例如 airbyte:salesforce:orders" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="form.type" class="full">
            <el-option label="业务系统" value="business_system" />
            <el-option label="视频" value="video" />
            <el-option label="计算机使用轨迹" value="computer_use" />
          </el-select>
        </el-form-item>
        <el-form-item label="健康状态">
          <el-select v-model="form.health" class="full">
            <el-option label="ok" value="ok" />
            <el-option label="unknown" value="unknown" />
            <el-option label="down" value="down" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button type="primary" @click="submitDialog">保存</el-button>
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
.error-alert { margin-bottom: 16px; }
.full { width: 100%; }
.health { font-family: var(--uc-mono); font-size: 12px; }
.health.ok { color: var(--uc-cyan); }
.health.down { color: var(--uc-red); }
.health.unknown { color: var(--uc-muted); }
</style>
