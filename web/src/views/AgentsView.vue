<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  approveRequest, createAgent, createAgentPipeline, createWorkspaceRule,
  deleteAgent, deleteAgentPipeline, deleteMemoryEntry, deleteWorkspaceRule,
  evictMemory, executeSecurityAction, getAgentPipelineRuns, getAgentRuns,
  getAgents, getApprovals, getMemoryEntries, getMemoryLayers, getSecurityStatus,
  getWorkspaceRules, inspectSecurityText, rejectRequest, resetSecurityCircuit,
  runAgent, runAgentPipeline, shareMemory, updateAgent, updateAgentPipeline,
  updateWorkspaceRule, writeMemoryEntry,
  type AgentPipelineRow, type AgentPipelineRunRow, type AgentRow,
  type AgentRunRow, type ApprovalRow, type MemoryEntryRow,
  type MemoryStatusRow, type ProposalResult, type SecurityStatusRow,
  type WorkspaceRuleRow,
} from '../api/client'

const activeTab = ref('agents')
const loading = ref(false)
const busy = ref(false)
const errorMessage = ref('')

const agents = ref<AgentRow[]>([])
const agentPipelines = ref<AgentPipelineRow[]>([])
const agentRuns = ref<AgentRunRow[]>([])
const pipelineRuns = ref<AgentPipelineRunRow[]>([])
const selectedAgentRun = ref<AgentRunRow | null>(null)
const selectedPipelineRun = ref<AgentPipelineRunRow | null>(null)

const rules = ref<WorkspaceRuleRow[]>([])
const approvals = ref<ApprovalRow[]>([])
const approvalFilter = ref('')

const memoryStatus = ref<MemoryStatusRow | null>(null)
const memoryEntries = ref<MemoryEntryRow[]>([])
const memoryWorkspace = ref('sales')
const memoryLayer = ref('')
const memoryQuery = ref('')
const memorySession = ref('')
const memoryKey = ref('')

const securityStatus = ref<SecurityStatusRow | null>(null)
const circuitScope = ref('sales')
const inspectText = ref('')
const inspectResult = ref<Record<string, unknown> | null>(null)

const hitlAction = ref('pipeline_run')
const hitlParams = ref('{\n  "pipeline_id": "pipeline-sales-orders"\n}')
const hitlApprovalId = ref('')
const hitlResult = ref<Record<string, unknown> | null>(null)

const agentDialogOpen = ref(false)
const agentDialogMode = ref<'create' | 'edit'>('create')
const agentEditingId = ref('')
const agentSpec = ref('')

const pipelineDialogOpen = ref(false)
const pipelineDialogMode = ref<'create' | 'edit'>('create')
const pipelineEditingId = ref('')
const pipelineSpec = ref('')

const ruleDialogOpen = ref(false)
const ruleDialogMode = ref<'create' | 'edit'>('create')
const ruleEditingId = ref('')
const ruleSpec = ref('')

const runDialogOpen = ref(false)
const runMode = ref<'agent' | 'pipeline'>('agent')
const runTargetId = ref('')
const runObjective = ref('')
const runTool = ref('')
const runParams = ref('{}')
const runTokenBudget = ref(8000)
const runSessionId = ref('')

const memoryDialogOpen = ref(false)
const memoryForm = ref({
  layer: 'l3_long_term',
  workspace: 'sales',
  session_id: '',
  key: '',
  content: '',
  tags: '',
  importance: 0.5,
  ttl_seconds: '',
  shared_workspaces: '',
})

const shareDialogOpen = ref(false)
const shareForm = ref({
  memory_id: '',
  workspace: 'sales',
  content: '',
  shared_workspaces: 'ops',
  reason: '',
})

const layerLabels: Record<string, string> = {
  l1_working: 'L1 工作记忆',
  l2_episodic: 'L2 短期情景记忆',
  l3_long_term: 'L3 长期结构化记忆',
  l4_shared: 'L4 共享知识',
}

const agentTemplate = {
  agent_id: 'agent-demo',
  name: '示例子 Agent',
  description: '',
  role: 'retriever',
  workspace: 'sales',
  owner: 'owner',
  status: 'active',
  allowed_tools: ['search_context', 'get_fact', 'explain_provenance'],
  scopes: ['sales:read', 'timeseries:read'],
  instructions: '仅基于受控上下文回答，必须引用 fact_id 与 provenance。',
  tags: [],
}

const pipelineTemplate = {
  pipeline_id: 'pipeline-demo',
  name: '示例子 Agent 流水线',
  description: '',
  workspace: 'sales',
  enabled: true,
  steps: [
    {
      step_id: 'gather',
      agent_id: 'agent-research',
      tool: 'search_context',
      params: { query: '{objective}', token_budget: 2000 },
    },
  ],
}

const ruleTemplate = {
  rule_id: 'wr-demo',
  workspace: 'sales',
  title: '示例规则',
  content: '回答必须引用 fact_id 与 provenance。',
  priority: 50,
  enabled: true,
  owner: 'owner',
  tags: [],
}

const previewJson = computed(() => {
  if (selectedAgentRun.value) return JSON.stringify(selectedAgentRun.value.output, null, 2)
  if (selectedPipelineRun.value) return JSON.stringify(selectedPipelineRun.value.output, null, 2)
  return ''
})

function parseJsonObject(text: string, label: string): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(text || '{}')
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

function formatList(value: string): string[] {
  return value.split(',').map((item) => item.trim()).filter(Boolean)
}

async function loadAgents(): Promise<void> {
  const [agentRes, runRes, pipelineRunRes] = await Promise.all([
    getAgents(), getAgentRuns(), getAgentPipelineRuns(),
  ])
  agents.value = agentRes.agents
  agentPipelines.value = agentRes.pipelines
  agentRuns.value = runRes
  pipelineRuns.value = pipelineRunRes
}

async function loadMemory(): Promise<void> {
  const [status, entries] = await Promise.all([
    getMemoryLayers(memoryWorkspace.value),
    getMemoryEntries({
      layer: memoryLayer.value || undefined,
      workspace: memoryWorkspace.value,
      session_id: memorySession.value || undefined,
      key: memoryKey.value || undefined,
      q: memoryQuery.value || undefined,
      limit: 50,
    }),
  ])
  memoryStatus.value = status
  memoryEntries.value = entries
}

async function loadSecurity(): Promise<void> {
  securityStatus.value = await getSecurityStatus(circuitScope.value)
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const [ruleRes, approvalRes] = await Promise.all([
      getWorkspaceRules(),
      getApprovals(approvalFilter.value || undefined),
      loadAgents(),
      loadMemory(),
      loadSecurity(),
    ])
    rules.value = ruleRes
    approvals.value = approvalRes
    errorMessage.value = ''
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '加载智能体数据失败'
  } finally {
    loading.value = false
  }
}

async function refreshApprovals(): Promise<void> {
  approvals.value = await getApprovals(approvalFilter.value || undefined)
}

function notifyProposal(result: ProposalResult, label: string): void {
  if (result.applied) {
    ElMessage.success(`${label}已生效`)
  } else if (result.approval) {
    ElMessage.warning(`${label}已提交 Owner 审批: ${result.approval.approval_id}`)
  } else {
    ElMessage.success(`${label}已提交`)
  }
}

function openCreateAgent(): void {
  agentDialogMode.value = 'create'
  agentEditingId.value = ''
  agentSpec.value = JSON.stringify(agentTemplate, null, 2)
  agentDialogOpen.value = true
}

function openEditAgent(agent: AgentRow): void {
  agentDialogMode.value = 'edit'
  agentEditingId.value = agent.agent_id
  const { revision: _revision, created_at: _createdAt, updated_at: _updatedAt, created_by: _createdBy, ...editable } = agent
  agentSpec.value = JSON.stringify(editable, null, 2)
  agentDialogOpen.value = true
}

async function submitAgent(): Promise<void> {
  const payload = parseJsonObject(agentSpec.value, 'Agent 定义')
  if (!payload) return
  busy.value = true
  try {
    const result = agentDialogMode.value === 'edit' && agentEditingId.value
      ? await updateAgent(agentEditingId.value, payload)
      : await createAgent(payload)
    notifyProposal(result, 'Agent 变更')
    agentDialogOpen.value = false
    await loadAgents()
    await refreshApprovals()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存 Agent 失败')
  } finally {
    busy.value = false
  }
}

async function removeAgent(agentId: string): Promise<void> {
  try {
    notifyProposal(await deleteAgent(agentId), 'Agent 删除')
    await loadAgents()
    await refreshApprovals()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除 Agent 失败')
  }
}

function openCreatePipeline(): void {
  pipelineDialogMode.value = 'create'
  pipelineEditingId.value = ''
  pipelineSpec.value = JSON.stringify(pipelineTemplate, null, 2)
  pipelineDialogOpen.value = true
}

function openEditPipeline(pipeline: AgentPipelineRow): void {
  pipelineDialogMode.value = 'edit'
  pipelineEditingId.value = pipeline.pipeline_id
  const { revision: _revision, created_at: _createdAt, updated_at: _updatedAt, created_by: _createdBy, ...editable } = pipeline
  pipelineSpec.value = JSON.stringify(editable, null, 2)
  pipelineDialogOpen.value = true
}

async function submitPipeline(): Promise<void> {
  const payload = parseJsonObject(pipelineSpec.value, 'Agent 流水线定义')
  if (!payload) return
  busy.value = true
  try {
    const result = pipelineDialogMode.value === 'edit' && pipelineEditingId.value
      ? await updateAgentPipeline(pipelineEditingId.value, payload)
      : await createAgentPipeline(payload)
    notifyProposal(result, '流水线变更')
    pipelineDialogOpen.value = false
    await loadAgents()
    await refreshApprovals()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存流水线失败')
  } finally {
    busy.value = false
  }
}

async function removePipeline(pipelineId: string): Promise<void> {
  try {
    notifyProposal(await deleteAgentPipeline(pipelineId), '流水线删除')
    await loadAgents()
    await refreshApprovals()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除流水线失败')
  }
}

function openRunAgent(agent: AgentRow): void {
  runMode.value = 'agent'
  runTargetId.value = agent.agent_id
  runObjective.value = '订单金额与区域分布'
  runTool.value = ''
  runParams.value = '{}'
  runTokenBudget.value = 8000
  runSessionId.value = ''
  runDialogOpen.value = true
}

function openRunPipeline(pipeline: AgentPipelineRow): void {
  runMode.value = 'pipeline'
  runTargetId.value = pipeline.pipeline_id
  runObjective.value = '订单金额与区域分布'
  runTool.value = ''
  runParams.value = '{}'
  runTokenBudget.value = 8000
  runSessionId.value = ''
  runDialogOpen.value = true
}

async function submitRun(): Promise<void> {
  if (!runObjective.value.trim()) {
    ElMessage.warning('objective 不能为空')
    return
  }
  const params = parseJsonObject(runParams.value, '工具参数')
  if (!params) return
  busy.value = true
  try {
    if (runMode.value === 'agent') {
      const run = await runAgent(runTargetId.value, {
        objective: runObjective.value.trim(),
        tool: runTool.value.trim() || undefined,
        params,
        token_budget: runTokenBudget.value,
        session_id: runSessionId.value.trim() || undefined,
      })
      selectedAgentRun.value = run
      selectedPipelineRun.value = null
      if (run.status === 'succeeded') ElMessage.success(`Agent 运行成功，产出 ${run.steps[0]?.fact_ids.length ?? 0} 条 fact`)
      else ElMessage.warning(`Agent 运行失败: ${run.error_code} ${run.error}`)
    } else {
      const run = await runAgentPipeline(runTargetId.value, {
        objective: runObjective.value.trim(),
        params,
        token_budget: runTokenBudget.value,
        session_id: runSessionId.value.trim() || undefined,
      })
      selectedPipelineRun.value = run
      selectedAgentRun.value = null
      if (run.status === 'succeeded') ElMessage.success(`流水线运行成功，共 ${run.steps.length} 步`)
      else ElMessage.warning(`流水线运行失败: ${run.error_code} ${run.error}`)
    }
    runDialogOpen.value = false
    await loadAgents()
    await loadMemory()
    await loadSecurity()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '运行失败')
  } finally {
    busy.value = false
  }
}

function openCreateRule(): void {
  ruleDialogMode.value = 'create'
  ruleEditingId.value = ''
  ruleSpec.value = JSON.stringify(ruleTemplate, null, 2)
  ruleDialogOpen.value = true
}

function openEditRule(rule: WorkspaceRuleRow): void {
  ruleDialogMode.value = 'edit'
  ruleEditingId.value = rule.rule_id
  const { version: _version, revision: _revision, created_at: _createdAt, updated_at: _updatedAt, created_by: _createdBy, ...editable } = rule
  ruleSpec.value = JSON.stringify(editable, null, 2)
  ruleDialogOpen.value = true
}

async function submitRule(): Promise<void> {
  const payload = parseJsonObject(ruleSpec.value, '工作区规则')
  if (!payload) return
  busy.value = true
  try {
    const result = ruleDialogMode.value === 'edit' && ruleEditingId.value
      ? await updateWorkspaceRule(ruleEditingId.value, payload)
      : await createWorkspaceRule(payload)
    notifyProposal(result, '工作区规则变更')
    ruleDialogOpen.value = false
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存规则失败')
  } finally {
    busy.value = false
  }
}

async function removeRule(ruleId: string): Promise<void> {
  try {
    notifyProposal(await deleteWorkspaceRule(ruleId), '规则删除')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除规则失败')
  }
}

async function approve(approvalId: string): Promise<void> {
  try {
    await approveRequest(approvalId, 'Owner 审核通过')
    ElMessage.success('审批已通过')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '审批失败')
  }
}

async function reject(approvalId: string): Promise<void> {
  try {
    await rejectRequest(approvalId, 'Owner 拒绝')
    ElMessage.success('审批已拒绝')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '拒绝失败')
  }
}

async function submitHitl(): Promise<void> {
  const params = parseJsonObject(hitlParams.value, '动作参数')
  if (!params) return
  busy.value = true
  try {
    hitlResult.value = await executeSecurityAction({
      action: hitlAction.value,
      params,
      approval_id: hitlApprovalId.value.trim() || undefined,
    })
    ElMessage.success('高风险动作已执行')
    await load()
  } catch (error) {
    hitlResult.value = null
    const message = error instanceof Error ? error.message : '执行失败'
    ElMessage.warning(message)
    await refreshApprovals()
  } finally {
    busy.value = false
  }
}

function openWriteMemory(): void {
  memoryForm.value = {
    layer: 'l3_long_term',
    workspace: memoryWorkspace.value,
    session_id: '',
    key: '',
    content: '',
    tags: '',
    importance: 0.5,
    ttl_seconds: '',
    shared_workspaces: '',
  }
  memoryDialogOpen.value = true
}

async function submitMemory(): Promise<void> {
  const form = memoryForm.value
  if (!form.content.trim()) {
    ElMessage.warning('content 不能为空')
    return
  }
  const payload: Record<string, unknown> = {
    layer: form.layer,
    workspace: form.workspace,
    content: form.content,
    importance: form.importance,
    tags: formatList(form.tags),
  }
  if (form.session_id.trim()) payload.session_id = form.session_id.trim()
  if (form.key.trim()) payload.key = form.key.trim()
  if (form.ttl_seconds.trim()) payload.ttl_seconds = Number(form.ttl_seconds)
  if (form.shared_workspaces.trim()) payload.shared_workspaces = formatList(form.shared_workspaces)
  busy.value = true
  try {
    const result = await writeMemoryEntry(payload)
    if ('applied' in result && typeof (result as ProposalResult).applied === 'boolean') {
      notifyProposal(result as ProposalResult, '共享记忆写入')
    } else {
      ElMessage.success('记忆已写入')
    }
    memoryDialogOpen.value = false
    memoryWorkspace.value = form.workspace
    await loadMemory()
    await refreshApprovals()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '写入记忆失败')
  } finally {
    busy.value = false
  }
}

function openShareMemory(entry: MemoryEntryRow): void {
  shareForm.value = {
    memory_id: entry.memory_id,
    workspace: entry.workspace,
    content: entry.content,
    shared_workspaces: entry.workspace === 'sales' ? 'ops' : 'sales',
    reason: '',
  }
  shareDialogOpen.value = true
}

async function submitShare(): Promise<void> {
  const form = shareForm.value
  busy.value = true
  try {
    const result = form.memory_id
      ? await shareMemory({
        memory_id: form.memory_id,
        workspace: form.workspace,
        shared_workspaces: formatList(form.shared_workspaces),
        reason: form.reason,
      })
      : await writeMemoryEntry({
        layer: 'l4_shared',
        workspace: form.workspace,
        content: form.content,
        shared_workspaces: formatList(form.shared_workspaces),
        reason: form.reason,
      })
    const proposal = result as ProposalResult
    if ('applied' in proposal) notifyProposal(proposal, '共享记忆')
    else ElMessage.success('共享记忆已写入')
    shareDialogOpen.value = false
    await loadMemory()
    await refreshApprovals()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '共享记忆失败')
  } finally {
    busy.value = false
  }
}

async function removeMemory(entry: MemoryEntryRow): Promise<void> {
  try {
    await deleteMemoryEntry(entry.memory_id, entry.workspace)
    ElMessage.success('记忆已删除')
    await loadMemory()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除记忆失败')
  }
}

async function evict(): Promise<void> {
  try {
    const result = await evictMemory({ workspace: memoryWorkspace.value })
    ElMessage.success(`已清理 ${result.removed} 条过期记忆`)
    await loadMemory()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清理记忆失败')
  }
}

async function resetCircuit(): Promise<void> {
  try {
    await resetSecurityCircuit(circuitScope.value)
    ElMessage.success('熔断已重置（需 Owner 身份）')
    await loadSecurity()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '重置熔断失败（需要 Owner 身份）')
  }
}

async function inspect(): Promise<void> {
  if (!inspectText.value.trim()) {
    ElMessage.warning('请输入待检测文本')
    return
  }
  try {
    inspectResult.value = await inspectSecurityText(inspectText.value)
    if (inspectResult.value.flagged) ElMessage.warning('双引擎检测命中')
    else ElMessage.success('未检测到注入特征')
  } catch (error) {
    inspectResult.value = null
    ElMessage.error(error instanceof Error ? error.message : '检测失败')
  }
}

function layerLabel(layer: string): string {
  return layerLabels[layer] ?? layer
}

function inspectAgentRun(run: AgentRunRow): void {
  selectedAgentRun.value = run
  selectedPipelineRun.value = null
}

function inspectPipelineRun(run: AgentPipelineRunRow): void {
  selectedPipelineRun.value = run
  selectedAgentRun.value = null
}

function statusTagType(status: string): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'succeeded' || status === 'approved' || status === 'applied' || status === 'active') return 'success'
  if (status === 'pending') return 'warning'
  if (status === 'failed' || status === 'rejected' || status === 'denied') return 'danger'
  return 'info'
}

onMounted(load)
</script>

<template>
  <el-card>
    <template #header>
      <div class="header-row">
        <span>多 Agent 与安全加固</span>
        <div>
          <el-button size="small" :loading="loading" @click="load">刷新</el-button>
          <el-button size="small" type="primary" @click="openCreateAgent">新建 Agent</el-button>
          <el-button size="small" @click="openCreatePipeline">新建流水线</el-button>
          <el-button size="small" @click="openCreateRule">新建规则</el-button>
          <el-button size="small" @click="openWriteMemory">写入记忆</el-button>
        </div>
      </div>
    </template>

    <el-alert v-if="errorMessage" :title="errorMessage" type="error" :closable="false" show-icon />

    <el-tabs v-model="activeTab">
      <el-tab-pane label="智能体与运行" name="agents">
        <div class="section-title">子 Agent 定义（修改需 Owner 审核）</div>
        <el-table :data="agents" size="small" style="width: 100%">
          <el-table-column prop="agent_id" label="Agent ID" min-width="150" />
          <el-table-column prop="name" label="名称" min-width="150" />
          <el-table-column prop="role" label="角色" width="100" />
          <el-table-column prop="workspace" label="工作区" width="100" />
          <el-table-column prop="owner" label="Owner" width="90" />
          <el-table-column label="允许工具" min-width="220">
            <template #default="{ row }">
              <el-tag v-for="tool in (row as AgentRow).allowed_tools" :key="tool" size="small" class="tag-gap">{{ tool }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="Scopes" min-width="180">
            <template #default="{ row }">
              <el-tag v-for="scope in (row as AgentRow).scopes" :key="scope" size="small" type="info" class="tag-gap">{{ scope }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag :type="(row as AgentRow).status === 'active' ? 'success' : 'info'" size="small">{{ (row as AgentRow).status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="220">
            <template #default="{ row }">
              <el-button size="small" type="primary" @click="openRunAgent(row as AgentRow)">运行</el-button>
              <el-button size="small" @click="openEditAgent(row as AgentRow)">编辑</el-button>
              <el-button size="small" type="danger" @click="removeAgent((row as AgentRow).agent_id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="section-title">子 Agent 流水线</div>
        <el-table :data="agentPipelines" size="small" style="width: 100%">
          <el-table-column prop="pipeline_id" label="流水线 ID" min-width="170" />
          <el-table-column prop="name" label="名称" min-width="170" />
          <el-table-column prop="workspace" label="工作区" width="100" />
          <el-table-column label="步骤" min-width="260">
            <template #default="{ row }">
              <el-tag v-for="step in (row as AgentPipelineRow).steps" :key="step.step_id" size="small" class="tag-gap">
                {{ step.step_id }}:{{ step.agent_id }}.{{ step.tool }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="revision" label="修订" width="70" />
          <el-table-column label="操作" width="220">
            <template #default="{ row }">
              <el-button size="small" type="primary" @click="openRunPipeline(row as AgentPipelineRow)">运行</el-button>
              <el-button size="small" @click="openEditPipeline(row as AgentPipelineRow)">编辑</el-button>
              <el-button size="small" type="danger" @click="removePipeline((row as AgentPipelineRow).pipeline_id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="section-title">Agent 运行历史</div>
        <el-table :data="agentRuns" size="small" style="width: 100%" @row-click="inspectAgentRun">
          <el-table-column prop="run_id" label="运行 ID" min-width="170" />
          <el-table-column prop="agent_id" label="Agent" min-width="140" />
          <el-table-column prop="workspace" label="工作区" width="90" />
          <el-table-column prop="objective" label="目标" min-width="160" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag :type="statusTagType((row as AgentRunRow).status)" size="small">{{ (row as AgentRunRow).status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="error_code" label="错误码" min-width="130" />
          <el-table-column prop="tokens_used" label="Tokens" width="80" />
          <el-table-column label="工作区规则" min-width="180">
            <template #default="{ row }">
              <el-tag v-for="ruleId in (row as AgentRunRow).workspace_rule_ids" :key="ruleId" size="small" class="tag-gap">{{ ruleId }}</el-tag>
            </template>
          </el-table-column>
        </el-table>

        <div class="section-title">流水线运行历史</div>
        <el-table :data="pipelineRuns" size="small" style="width: 100%" @row-click="inspectPipelineRun">
          <el-table-column prop="pipeline_run_id" label="运行 ID" min-width="170" />
          <el-table-column prop="pipeline_id" label="流水线" min-width="170" />
          <el-table-column prop="objective" label="目标" min-width="150" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag :type="statusTagType((row as AgentPipelineRunRow).status)" size="small">{{ (row as AgentPipelineRunRow).status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="步骤" min-width="240">
            <template #default="{ row }">
              <el-tag v-for="step in (row as AgentPipelineRunRow).steps" :key="step.step_id" size="small" :type="statusTagType(step.status)" class="tag-gap">
                {{ step.step_id }}:{{ step.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="error_code" label="错误码" min-width="120" />
        </el-table>

        <div v-if="selectedAgentRun || selectedPipelineRun" class="detail-panel">
          <div class="section-title">
            运行详情 {{ selectedAgentRun ? selectedAgentRun.run_id : selectedPipelineRun?.pipeline_run_id }}
          </div>
          <div v-if="selectedAgentRun">
            <div>Agent: {{ selectedAgentRun.agent_id }} 状态: <el-tag :type="statusTagType(selectedAgentRun.status)" size="small">{{ selectedAgentRun.status }}</el-tag> Tokens: {{ selectedAgentRun.tokens_used }}/{{ selectedAgentRun.token_budget }}</div>
            <div v-if="selectedAgentRun.error" class="error-text">错误({{ selectedAgentRun.error_code }}): {{ selectedAgentRun.error }}</div>
            <div v-if="selectedAgentRun.workspace_rules.length">
              工作区规则:
              <el-tag v-for="rule in selectedAgentRun.workspace_rules" :key="String(rule.rule_id)" size="small" class="tag-gap">{{ rule.title }}</el-tag>
            </div>
          </div>
          <div v-if="selectedPipelineRun">
            <div>流水线: {{ selectedPipelineRun.pipeline_id }} 状态: <el-tag :type="statusTagType(selectedPipelineRun.status)" size="small">{{ selectedPipelineRun.status }}</el-tag> Tokens: {{ selectedPipelineRun.tokens_used }}/{{ selectedPipelineRun.token_budget }}</div>
            <div v-if="selectedPipelineRun.error" class="error-text">错误({{ selectedPipelineRun.error_code }}): {{ selectedPipelineRun.error }}</div>
          </div>
          <el-table :data="selectedAgentRun ? selectedAgentRun.steps : selectedPipelineRun?.steps ?? []" size="small" style="width: 100%; margin-top: 8px">
            <el-table-column prop="step_id" label="步骤" width="110" />
            <el-table-column prop="agent_id" label="Agent" min-width="140" />
            <el-table-column prop="tool" label="工具" min-width="150" />
            <el-table-column prop="status" label="状态" width="90" />
            <el-table-column prop="error_code" label="错误码" min-width="130" />
            <el-table-column prop="error" label="错误信息" min-width="220" />
            <el-table-column prop="duration_ms" label="耗时ms" width="80" />
          </el-table>
          <pre class="json-pre">{{ previewJson }}</pre>
        </div>
      </el-tab-pane>

      <el-tab-pane label="工作区规则" name="rules">
        <el-table :data="rules" size="small" style="width: 100%">
          <el-table-column prop="rule_id" label="规则 ID" min-width="160" />
          <el-table-column prop="workspace" label="工作区" width="90" />
          <el-table-column prop="title" label="标题" min-width="160" />
          <el-table-column prop="content" label="内容" min-width="260" />
          <el-table-column prop="priority" label="优先级" width="80" />
          <el-table-column prop="version" label="版本" width="70" />
          <el-table-column label="启用" width="70">
            <template #default="{ row }">
              <el-tag :type="(row as WorkspaceRuleRow).enabled ? 'success' : 'info'" size="small">{{ (row as WorkspaceRuleRow).enabled ? '是' : '否' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="160">
            <template #default="{ row }">
              <el-button size="small" @click="openEditRule(row as WorkspaceRuleRow)">编辑</el-button>
              <el-button size="small" type="danger" @click="removeRule((row as WorkspaceRuleRow).rule_id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="Owner 审批与 HITL" name="approvals">
        <div class="inline-controls">
          <el-select v-model="approvalFilter" placeholder="全部状态" style="width: 160px" @change="refreshApprovals">
            <el-option label="全部" value="" />
            <el-option label="待审批" value="pending" />
            <el-option label="已通过" value="approved" />
            <el-option label="已拒绝" value="rejected" />
          </el-select>
          <el-button size="small" @click="refreshApprovals">刷新审批</el-button>
        </div>
        <el-table :data="approvals" size="small" style="width: 100%">
          <el-table-column prop="approval_id" label="申请 ID" min-width="170" />
          <el-table-column prop="kind" label="类型" width="110" />
          <el-table-column prop="action" label="动作" min-width="150" />
          <el-table-column prop="resource_id" label="资源" min-width="150" />
          <el-table-column prop="requested_by" label="申请人" width="90" />
          <el-table-column prop="owner" label="Owner" width="80" />
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag :type="statusTagType((row as ApprovalRow).status)" size="small">{{ (row as ApprovalRow).status }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="已应用" width="80">
            <template #default="{ row }">{{ (row as ApprovalRow).applied ? '是' : '否' }}</template>
          </el-table-column>
          <el-table-column prop="decided_by" label="审批人" width="90" />
          <el-table-column label="操作" width="170">
            <template #default="{ row }">
              <el-button v-if="(row as ApprovalRow).status === 'pending'" size="small" type="success" @click="approve((row as ApprovalRow).approval_id)">通过</el-button>
              <el-button v-if="(row as ApprovalRow).status === 'pending'" size="small" type="danger" @click="reject((row as ApprovalRow).approval_id)">拒绝</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="section-title">高风险动作（HITL）</div>
        <div class="inline-controls">
          <el-select v-model="hitlAction" style="width: 200px">
            <el-option label="pipeline_run" value="pipeline_run" />
            <el-option label="quality_rule_upsert" value="quality_rule_upsert" />
          </el-select>
          <el-input v-model="hitlApprovalId" placeholder="已通过的审批 ID（可留空）" style="max-width: 240px" />
          <el-button type="primary" :loading="busy" @click="submitHitl">执行动作</el-button>
        </div>
        <el-input v-model="hitlParams" type="textarea" :rows="4" placeholder="params JSON" />
        <pre v-if="hitlResult" class="json-pre">{{ JSON.stringify(hitlResult, null, 2) }}</pre>
      </el-tab-pane>

      <el-tab-pane label="四层记忆" name="memory">
        <div class="inline-controls">
          <el-input v-model="memoryWorkspace" placeholder="工作区" style="max-width: 120px" />
          <el-select v-model="memoryLayer" placeholder="全部记忆层" style="width: 190px" clearable @change="loadMemory">
            <el-option label="全部" value="" />
            <el-option v-for="(label, key) in layerLabels" :key="key" :label="label" :value="key" />
          </el-select>
          <el-input v-model="memorySession" placeholder="session_id（L1）" style="max-width: 160px" />
          <el-input v-model="memoryKey" placeholder="key（L3）" style="max-width: 160px" />
          <el-input v-model="memoryQuery" placeholder="关键词" style="max-width: 180px" />
          <el-button size="small" type="primary" @click="loadMemory">检索</el-button>
          <el-button size="small" @click="evict">清理过期</el-button>
          <el-button size="small" @click="openWriteMemory">写入记忆</el-button>
        </div>
        <div class="summary-line">
          <el-tag v-for="layer in memoryStatus?.layers ?? []" :key="layer.layer" size="small">
            {{ layer.label }}: {{ layer.count }}
          </el-tag>
          <el-tag type="info" size="small">总有效条目 {{ memoryStatus?.total ?? 0 }}（工作区 {{ memoryWorkspace }}）</el-tag>
        </div>
        <el-table :data="memoryEntries" size="small" style="width: 100%">
          <el-table-column prop="memory_id" label="记忆 ID" min-width="170" />
          <el-table-column label="层级" width="140">
            <template #default="{ row }">
              <el-tag size="small">{{ layerLabel((row as MemoryEntryRow).layer) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="workspace" label="工作区" width="90" />
          <el-table-column prop="key" label="Key" min-width="120" />
          <el-table-column prop="content" label="内容" min-width="240" />
          <el-table-column prop="version" label="版本" width="70" />
          <el-table-column prop="expires_at" label="过期时间" min-width="170" />
          <el-table-column label="共享范围" min-width="130">
            <template #default="{ row }">
              <el-tag v-for="ws in (row as MemoryEntryRow).shared_workspaces" :key="ws" size="small" class="tag-gap">{{ ws }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="170">
            <template #default="{ row }">
              <el-button size="small" @click="openShareMemory(row as MemoryEntryRow)">共享</el-button>
              <el-button size="small" type="danger" @click="removeMemory(row as MemoryEntryRow)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="安全加固" name="security">
        <div class="section-title">安全配置（含 AST LIMIT 上限 / HITL 动作 / 双引擎开关）</div>
        <pre class="json-pre">{{ JSON.stringify(securityStatus?.config ?? {}, null, 2) }}</pre>
        <div class="inline-controls">
          <el-input v-model="circuitScope" placeholder="熔断 scope（workspace）" style="max-width: 180px" />
          <el-button size="small" @click="loadSecurity">查看熔断状态</el-button>
          <el-button size="small" type="warning" @click="resetCircuit">Owner 重置熔断</el-button>
        </div>
        <div v-if="securityStatus?.circuit" class="detail-panel">
          <div>
            scope: {{ securityStatus.circuit.scope }}
            <el-tag :type="securityStatus.circuit.open ? 'danger' : 'success'" size="small">
              {{ securityStatus.circuit.open ? '已熔断' : '正常' }}
            </el-tag>
            触发因子: {{ securityStatus.circuit.tripped_factors.join(',') || '-' }}
            窗口: {{ securityStatus.circuit.window_minutes }} 分钟
          </div>
          <div>
            计数 / 阈值:
            <el-tag v-for="(count, factor) in securityStatus.circuit.factors" :key="factor" size="small" class="tag-gap">
              {{ factor }} {{ count }}/{{ securityStatus.circuit.thresholds[factor] }}
            </el-tag>
          </div>
        </div>
        <div class="section-title">已知熔断范围</div>
        <el-table :data="securityStatus?.scopes ?? []" size="small" style="width: 100%">
          <el-table-column prop="scope" label="Scope" width="140" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag :type="row.open ? 'danger' : 'success'" size="small">{{ row.open ? '已熔断' : '正常' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="tripped_factors" label="触发因子" min-width="160" />
          <el-table-column label="因子计数" min-width="220">
            <template #default="{ row }">
              <span v-for="(count, factor) in row.factors" :key="factor" class="tag-gap">{{ factor }}:{{ count }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="last_reset_at" label="最近重置" min-width="170" />
        </el-table>

        <div class="section-title">双引擎注入检测</div>
        <div class="inline-controls">
          <el-input v-model="inspectText" placeholder="输入待检测文本" style="max-width: 520px" />
          <el-button size="small" type="primary" @click="inspect">检测</el-button>
        </div>
        <pre v-if="inspectResult" class="json-pre">{{ JSON.stringify(inspectResult, null, 2) }}</pre>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="agentDialogOpen" :title="agentDialogMode === 'edit' ? '编辑 Agent' : '新建 Agent'" width="640px">
      <el-alert title="非 Owner 提交的变更会生成待审批申请，需 Owner 在「Owner 审批与 HITL」中通过后原子写回。" type="info" :closable="false" />
      <el-input v-model="agentSpec" type="textarea" :rows="16" />
      <template #footer>
        <el-button @click="agentDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitAgent">提交</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="pipelineDialogOpen" :title="pipelineDialogMode === 'edit' ? '编辑 Agent 流水线' : '新建 Agent 流水线'" width="640px">
      <el-input v-model="pipelineSpec" type="textarea" :rows="16" />
      <template #footer>
        <el-button @click="pipelineDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitPipeline">提交</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="ruleDialogOpen" :title="ruleDialogMode === 'edit' ? '编辑工作区规则' : '新建工作区规则'" width="640px">
      <el-input v-model="ruleSpec" type="textarea" :rows="14" />
      <template #footer>
        <el-button @click="ruleDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitRule">提交</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="runDialogOpen" :title="runMode === 'agent' ? `运行 Agent: ${runTargetId}` : `运行流水线: ${runTargetId}`" width="620px">
      <el-form label-width="110px">
        <el-form-item label="目标 objective">
          <el-input v-model="runObjective" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item v-if="runMode === 'agent'" label="工具">
          <el-input v-model="runTool" placeholder="留空按 Agent 默认工具" />
        </el-form-item>
        <el-form-item label="参数 JSON">
          <el-input v-model="runParams" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="token 预算">
          <el-input-number v-model="runTokenBudget" :min="1" :step="500" />
        </el-form-item>
        <el-form-item label="session_id">
          <el-input v-model="runSessionId" placeholder="可选，用于 L1 工作记忆" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="runDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitRun">开始运行</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="memoryDialogOpen" title="写入记忆" width="600px">
      <el-form label-width="120px">
        <el-form-item label="记忆层">
          <el-select v-model="memoryForm.layer" style="width: 100%">
            <el-option v-for="(label, key) in layerLabels" :key="key" :label="label" :value="key" />
          </el-select>
        </el-form-item>
        <el-form-item label="工作区">
          <el-input v-model="memoryForm.workspace" />
        </el-form-item>
        <el-form-item v-if="memoryForm.layer === 'l1_working'" label="session_id">
          <el-input v-model="memoryForm.session_id" />
        </el-form-item>
        <el-form-item v-if="memoryForm.layer === 'l3_long_term'" label="key">
          <el-input v-model="memoryForm.key" />
        </el-form-item>
        <el-form-item label="内容">
          <el-input v-model="memoryForm.content" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="标签（逗号分隔）">
          <el-input v-model="memoryForm.tags" />
        </el-form-item>
        <el-form-item label="重要性 0~1">
          <el-input-number v-model="memoryForm.importance" :min="0" :max="1" :step="0.1" />
        </el-form-item>
        <el-form-item label="TTL 秒（可选）">
          <el-input v-model="memoryForm.ttl_seconds" placeholder="留空使用层级默认值" />
        </el-form-item>
        <el-form-item v-if="memoryForm.layer === 'l4_shared'" label="共享工作区">
          <el-input v-model="memoryForm.shared_workspaces" placeholder="ops,sales 或 *" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="memoryDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitMemory">写入</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="shareDialogOpen" title="共享记忆（L4 需 Owner 审核）" width="560px">
      <el-form label-width="120px">
        <el-form-item label="记忆 ID / 工作区">
          <span>{{ shareForm.memory_id || '（新建）' }} / {{ shareForm.workspace }}</span>
        </el-form-item>
        <el-form-item v-if="!shareForm.memory_id" label="内容">
          <el-input v-model="shareForm.content" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="共享工作区">
          <el-input v-model="shareForm.shared_workspaces" placeholder="ops,sales 或 *" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="shareForm.reason" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="shareDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="submitShare">提交共享</el-button>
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
.section-title {
  margin: 16px 0 8px;
  font-weight: 600;
}
.summary-line {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 8px 0;
}
.inline-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
}
.detail-panel {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid #ebeef5;
  border-radius: 4px;
}
.error-text {
  color: #f56c6c;
  margin: 4px 0;
}
.tag-gap {
  margin-right: 4px;
  margin-bottom: 4px;
}
.json-pre {
  background: #f5f7fa;
  padding: 10px;
  border-radius: 4px;
  overflow: auto;
  max-height: 280px;
  font-size: 12px;
  margin-top: 8px;
}
</style>
