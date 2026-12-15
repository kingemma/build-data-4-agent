import { getAccessToken } from '../auth'

const BASE_URL = '/api/v1'

function authHeaders(): Record<string, string> {
  const accessToken = getAccessToken()
  if (!accessToken) throw new Error('未登录或访问令牌已过期')
  return { Authorization: `Bearer ${accessToken}` }
}

export interface MetricSummary {
  name: string
  value: number | null
  milestone: string | null
  detail: string
}

export interface EvaluationSummary {
  metrics: MetricSummary[]
  observation_count: number
}

export async function getEvaluations(): Promise<EvaluationSummary> {
  const response = await fetch(`${BASE_URL}/evaluations`, { headers: authHeaders() })
  if (!response.ok) {
    throw new Error(`评测接口返回 ${response.status}`)
  }
  return response.json() as Promise<EvaluationSummary>
}

export interface SourceRow {
  id: string
  type: string
  health: string
}

export interface TraceRow {
  trace_id: string
  occurred_at: string
  subject: string
  tenant: string
  tool: string
  params: Record<string, unknown>
  fact_ids: string[]
  followup_behavior: string
  outcome_score: number | null
  injection_reasons: string[]
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = { ...authHeaders(), 'Content-Type': 'application/json' }
  const response = await fetch(`${BASE_URL}${path}`, { ...init, headers })
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}))
    throw new Error((detail as { detail?: string }).detail ?? `接口返回 ${response.status}`)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export async function getJson<T>(path: string): Promise<T> {
  return request<T>(path)
}

export function createSource(payload: SourceRow): Promise<SourceRow> {
  return request('/sources', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateSource(id: string, payload: Partial<SourceRow>): Promise<SourceRow> {
  return request(`/sources/${encodeURIComponent(id)}`, {
    method: 'PATCH', body: JSON.stringify(payload),
  })
}

export function deleteSource(id: string): Promise<void> {
  return request(`/sources/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export function reconnectSource(id: string): Promise<SourceRow> {
  return request(`/sources/${encodeURIComponent(id)}/reconnect`, {
    method: 'POST', body: '{}',
  })
}

export interface MetricDefinition {
  metric_urn: string
  kind: 'core' | 'system'
  display_name: string
  aliases: string[]
  entity_type: string
  aggregation: 'count' | 'sum' | 'rate'
  field: string
  unit: string
  confidence: number
  claim_template: string
}

export type MetricEditablePatch = Partial<Pick<
  MetricDefinition, 'display_name' | 'aliases' | 'unit' | 'confidence' | 'claim_template'
>>

export interface MetricLineageMapping {
  metric_urn: string
  source_schema: string
  source_field: string
  entity_type: string
  transform: string
  confidence: number
  valid_from: string
  asset_ref: string | null
}

export interface MetricLineage {
  metric_urn: string
  mappings: MetricLineageMapping[]
}

export interface MetricUpdateResult {
  accepted: boolean
  metric: MetricDefinition
}

export function getMetrics(): Promise<MetricDefinition[]> {
  return getJson<MetricDefinition[]>('/metrics')
}

export function updateMetric(
  metricUrn: string,
  patch: MetricEditablePatch,
): Promise<MetricUpdateResult> {
  return request('/metrics', {
    method: 'PUT',
    body: JSON.stringify({ metric_urn: metricUrn, ...patch }),
  })
}

export function getMetricLineage(metricUrn: string): Promise<MetricLineage> {
  return getJson<MetricLineage>(`/metrics/${encodeURIComponent(metricUrn)}/lineage`)
}

export function getPolicies(): Promise<Record<string, string[]>> {
  return getJson<Record<string, string[]>>('/policies')
}

export function updatePolicies(
  policies: Record<string, string[]>,
): Promise<Record<string, string[]>> {
  return request('/policies', {
    method: 'PATCH',
    body: JSON.stringify({ policies }),
  })
}

export interface AssetRow {
  full_name: string
  namespace: string
  kind: string
  owner: string
  fields: Record<string, string>
  tags: string[]
  scopes: string[]
  source_ref: string
  mirror_status: '' | 'pending' | 'mirrored' | 'failed'
  mirrored_at: string | null
}

export interface AssetCreatePayload {
  namespace: string
  kind: string
  owner: string
  fields?: Record<string, string>
  tags?: string[]
  scopes?: string[]
  source_ref?: string
}

export function getAssets(): Promise<AssetRow[]> {
  return getJson<AssetRow[]>('/assets')
}

export function createAsset(payload: AssetCreatePayload): Promise<AssetRow> {
  return request('/assets', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateAssetScopes(
  fullName: string,
  scopes: string[],
): Promise<AssetRow & { effective_scopes: string[] }> {
  return request(`/assets/${encodeURIComponent(fullName)}/scopes`, {
    method: 'PATCH',
    body: JSON.stringify({ scopes }),
  })
}

export function syncAssetMirror(fullName: string): Promise<AssetRow> {
  return request(`/assets/${encodeURIComponent(fullName)}/sync`, {
    method: 'POST',
    body: '{}',
  })
}

export interface NamespaceScopeRow {
  namespace: string
  scopes: string[]
}

export function getAssetNamespaceScopes(): Promise<NamespaceScopeRow[]> {
  return getJson<NamespaceScopeRow[]>('/asset-namespaces/scopes')
}

export function updateAssetNamespaceScopes(
  namespace: string,
  scopes: string[],
): Promise<NamespaceScopeRow> {
  return request(`/asset-namespaces/scopes/${encodeURIComponent(namespace)}`, {
    method: 'PUT',
    body: JSON.stringify({ scopes }),
  })
}

export interface OboIssuancePayload {
  subject: string
  scopes: string[]
  actor_scopes?: string[]
}

export interface OboIssuanceResult {
  access_token: string
  token_type: string
  expires_in: number
  on_behalf_of: { subject: string; tenant: string; scopes: string[] }
  effective_scopes: string[]
}

export function issueOboToken(payload: OboIssuancePayload): Promise<OboIssuanceResult> {
  return request('/auth/obo', { method: 'POST', body: JSON.stringify(payload) })
}

export interface RowRule {
  field: string
  allowed_values: string[]
}

export interface ColumnRule {
  deny: string[]
  mask: string[]
}

export interface ScopePolicy {
  rows: RowRule[]
  columns: Record<string, ColumnRule>
  deny_tags: string[]
  require_tags: string[]
}

export interface DataPolicyDocument {
  version: string
  policies: Record<string, ScopePolicy>
}

export function getDataPolicies(): Promise<DataPolicyDocument> {
  return getJson<DataPolicyDocument>('/data-policies')
}

export function updateDataPolicies(
  policies: Record<string, ScopePolicy>,
): Promise<DataPolicyDocument> {
  return request('/data-policies', {
    method: 'PATCH',
    body: JSON.stringify({ policies }),
  })
}

export interface PolicyDecision {
  kind: string
  decision: string
  target: string
  reason: string
}

export interface TraceV2Row {
  trace_id: string
  occurred_at: string
  session_id: string
  span_id: string
  step_index: number
  subject: string
  tenant: string
  tool: string
  effective_scopes: string[]
  obo_subject: string
  params: Record<string, unknown>
  fact_ids: string[]
  asset_refs: string[]
  column_ids: string[]
  policy_decisions: PolicyDecision[]
  injection_reasons: string[]
  followup_behavior: string
  outcome_score: number | null
  plan: Record<string, unknown>
  result: Record<string, unknown>
  root_cause: string
}

export function getTracesV2(): Promise<TraceV2Row[]> {
  return getJson<TraceV2Row[]>('/traces/v2')
}
