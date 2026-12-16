<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  createVolume, deleteVolumeFile, getVolumeFiles, getVolumes,
  ingestVolumeFile, uploadVolumeFile,
  type VolumeFileRow, type VolumeRow,
} from '../api/client'

const volumes = ref<VolumeRow[]>([])
const selected = ref<VolumeRow | null>(null)
const files = ref<VolumeFileRow[]>([])
const keyword = ref('')
const loading = ref(false)
const filesLoading = ref(false)
const errorMessage = ref('')
const createOpen = ref(false)
const creating = ref(false)
const uploadOpen = ref(false)
const uploading = ref(false)
const ingestingPath = ref('')
const createForm = ref({ namespace: '', owner: '', tagsText: '', scopesText: '' })
const uploadForm = ref({
  path: '', content: '', mediaType: 'application/x-ndjson',
  sourceType: 'auto',
})

const filtered = computed(() => {
  const term = keyword.value.trim().toLowerCase()
  if (!term) return volumes.value
  return volumes.value.filter((item) =>
    item.full_name.toLowerCase().includes(term)
    || item.owner.toLowerCase().includes(term)
    || item.tags.some((tag) => tag.toLowerCase().includes(term)))
})

function parseList(text: string): string[] {
  return text.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
}

function formatBytes(value: number): string {
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / 1024 / 1024).toFixed(2)} MB`
}

async function load(): Promise<void> {
  loading.value = true
  try {
    volumes.value = await getVolumes()
    if (selected.value) {
      selected.value = volumes.value.find((item) => item.full_name === selected.value?.full_name) ?? null
    }
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载 Volume 失败'
  } finally {
    loading.value = false
  }
}

async function loadFiles(volume: VolumeRow): Promise<void> {
  selected.value = volume
  filesLoading.value = true
  try {
    files.value = await getVolumeFiles(volume.full_name)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '加载文件列表失败')
    files.value = []
  } finally {
    filesLoading.value = false
  }
}

function openCreate(): void {
  createForm.value = { namespace: '', owner: '', tagsText: '', scopesText: '' }
  createOpen.value = true
}

async function submitCreate(): Promise<void> {
  const namespace = createForm.value.namespace.trim()
  const owner = createForm.value.owner.trim()
  if (!namespace || !owner) {
    ElMessage.warning('命名空间与负责人必填')
    return
  }
  creating.value = true
  try {
    await createVolume({
      namespace,
      owner,
      tags: parseList(createForm.value.tagsText),
      scopes: parseList(createForm.value.scopesText),
    })
    createOpen.value = false
    ElMessage.success('Volume 已创建')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '创建失败')
  } finally {
    creating.value = false
  }
}

function openUpload(): void {
  if (!selected.value) {
    ElMessage.warning('请先选择 Volume')
    return
  }
  uploadForm.value = { path: '', content: '', mediaType: 'application/x-ndjson', sourceType: 'auto' }
  uploadOpen.value = true
}

async function submitUpload(): Promise<void> {
  if (!selected.value) return
  const path = uploadForm.value.path.trim()
  if (!path) {
    ElMessage.warning('文件路径必填')
    return
  }
  uploading.value = true
  try {
    const metadata: Record<string, unknown> = {}
    if (uploadForm.value.sourceType !== 'auto') metadata.source_type = uploadForm.value.sourceType
    await uploadVolumeFile(selected.value.full_name, {
      path,
      content: uploadForm.value.content,
      media_type: uploadForm.value.mediaType.trim() || 'application/octet-stream',
      metadata,
    })
    uploadOpen.value = false
    ElMessage.success('文件已纳管')
    await load()
    const refreshed = volumes.value.find((item) => item.full_name === selected.value?.full_name)
    if (refreshed) await loadFiles(refreshed)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '上传失败')
  } finally {
    uploading.value = false
  }
}

async function ingestFile(row: VolumeFileRow): Promise<void> {
  if (!selected.value) return
  ingestingPath.value = row.path
  try {
    const payload: { source_type?: string; scopes?: string[] } = {}
    const metaType = row.metadata?.source_type
    if (typeof metaType === 'string' && metaType) payload.source_type = metaType
    if (selected.value.scopes.length) payload.scopes = selected.value.scopes
    const result = await ingestVolumeFile(selected.value.full_name, row.path, payload)
    ElMessage.success(`已摄入 ${result.ingested} 条事件（${result.source_type}）`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '摄入失败')
  } finally {
    ingestingPath.value = ''
  }
}

async function removeFile(row: VolumeFileRow): Promise<void> {
  if (!selected.value) return
  try {
    await deleteVolumeFile(selected.value.full_name, row.path)
    ElMessage.success('文件已删除')
    const refreshed = volumes.value.find((item) => item.full_name === selected.value?.full_name)
    if (refreshed) await loadFiles(refreshed)
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  }
}

onMounted(load)
</script>

<template>
  <div class="volumes-page uc-page">
    <header class="page-head">
      <div>
        <h1>Volume 管理</h1>
        <p>视频 / CUA 等原始文件按内容寻址纳管，受资产目录 scope/标签 ACL 约束，可一键摄入为统一事件</p>
      </div>
      <div class="actions">
        <el-input v-model="keyword" clearable placeholder="搜索 Volume" class="filter" />
        <el-button :loading="loading" @click="load">刷新</el-button>
        <el-button type="primary" @click="openCreate">创建 Volume</el-button>
      </div>
    </header>

    <el-alert v-if="errorMessage" :title="errorMessage" type="error" :closable="false" class="note" />

    <el-table :data="filtered" size="small" highlight-current-row @row-click="loadFiles">
      <el-table-column prop="full_name" label="Volume" min-width="200" />
      <el-table-column prop="owner" label="负责人" width="120" />
      <el-table-column label="标签" min-width="140">
        <template #default="{ row }">
          <el-tag v-for="tag in row.tags" :key="tag" size="small" class="tag">{{ tag }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="可见 scope" min-width="160">
        <template #default="{ row }">
          {{ row.scopes.length ? row.scopes.join(', ') : '继承命名空间/租户' }}
        </template>
      </el-table-column>
      <el-table-column prop="file_count" label="文件数" width="90" />
      <el-table-column label="总大小" width="110">
        <template #default="{ row }">{{ formatBytes(row.total_bytes) }}</template>
      </el-table-column>
    </el-table>

    <el-card v-if="selected" class="files-card">
      <template #header>
        <div class="card-head">
          <span>{{ selected.full_name }} 文件</span>
          <el-button type="primary" size="small" @click="openUpload">登记文件</el-button>
        </div>
      </template>
      <el-table :data="files" size="small" v-loading="filesLoading">
        <el-table-column prop="path" label="路径" min-width="200" />
        <el-table-column prop="media_type" label="Media Type" width="180" />
        <el-table-column label="大小" width="100">
          <template #default="{ row }">{{ formatBytes(row.size_bytes) }}</template>
        </el-table-column>
        <el-table-column label="SHA256" width="140">
          <template #default="{ row }">{{ row.sha256.slice(0, 12) }}…</template>
        </el-table-column>
        <el-table-column label="操作" width="190">
          <template #default="{ row }">
            <el-button
              size="small"
              type="primary"
              :loading="ingestingPath === row.path"
              @click="ingestFile(row)"
            >摄入事件</el-button>
            <el-button size="small" type="danger" @click="removeFile(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="createOpen" title="创建 Volume" width="520px">
      <el-form label-width="88px">
        <el-form-item label="命名空间">
          <el-input v-model="createForm.namespace" placeholder="catalog.schema.volume" />
        </el-form-item>
        <el-form-item label="负责人">
          <el-input v-model="createForm.owner" placeholder="data-team" />
        </el-form-item>
        <el-form-item label="标签">
          <el-input v-model="createForm.tagsText" placeholder="video, raw" />
        </el-form-item>
        <el-form-item label="可见 scope">
          <el-input v-model="createForm.scopesText" placeholder="video:read（留空继承）" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createOpen = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="submitCreate">创建</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="uploadOpen" title="登记文件" width="640px">
      <el-form label-width="96px">
        <el-form-item label="文件路径">
          <el-input v-model="uploadForm.path" placeholder="frames/day1.jsonl" />
        </el-form-item>
        <el-form-item label="Media Type">
          <el-input v-model="uploadForm.mediaType" placeholder="application/x-ndjson" />
        </el-form-item>
        <el-form-item label="来源类型">
          <el-select v-model="uploadForm.sourceType">
            <el-option label="自动推断" value="auto" />
            <el-option label="video" value="video" />
            <el-option label="computer_use" value="computer_use" />
            <el-option label="business_system" value="business_system" />
          </el-select>
        </el-form-item>
        <el-form-item label="内容">
          <el-input
            v-model="uploadForm.content"
            type="textarea"
            :rows="10"
            placeholder="JSON 数组或 JSONL 文本"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="uploadOpen = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUpload">登记</el-button>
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
.filter {
  width: 220px;
}
.note {
  margin-bottom: 12px;
}
.tag {
  margin-right: 4px;
}
.files-card {
  margin-top: 16px;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
</style>
