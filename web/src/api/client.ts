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

export interface MetricVersionResult {
  created: MetricDefinition
  versions: MetricDefinition[]
}

export function createMetricVersion(
  metricUrn: string,
  changes: Partial<Omit<MetricDefinition, 'metric_urn' | 'kind'>>,
): Promise<MetricVersionResult> {
  return request(`/metrics/${encodeURIComponent(metricUrn)}/versions`, {
    method: 'POST',
    body: JSON.stringify(changes),
  })
}

export function getMetricVersions(
  metricUrn: string,
): Promise<{ metric_urn: string; versions: MetricDefinition[] }> {
  return getJson<{ metric_urn: string; versions: MetricDefinition[] }>(
    `/metrics/${encodeURIComponent(metricUrn)}/versions`,
  )
}

export interface OntologyAttribute {
  name: string
  display_name: string
  data_type: string
  source_field: string
  description: string
}

export interface OntologyEntity {
  entity_type: string
  display_name: string
  id_field: string
  description: string
  keywords: string[]
  metric_urns: string[]
  attributes: OntologyAttribute[]
}

export interface OntologyRelation {
  name: string
  from_entity: string
  to_entity: string
  left_field: string
  right_field: string
  join_type: string
  cardinality: string
  description: string
}

export interface OntologyRule {
  id: string
  kind: 'disambiguation' | 'validation'
  description: string
  scope: string
  when: { mentions?: string[]; terms?: string[]; entities?: string[] }
  then: { metric_urn?: string }
  condition: { require?: string }
}

export interface OntologyAction {
  name: string
  display_name: string
  operation: string
  description: string
  keywords: string[]
  metric_urns: string[]
  required_scopes: string[]
  dimensions_required: boolean
}

export interface OntologyDocument {
  version: string
  description: string
  entities: OntologyEntity[]
  relations: OntologyRelation[]
  rules: OntologyRule[]
  actions: OntologyAction[]
}

export interface OntologyVersionInfo {
  version: string
  active: boolean
}

export interface DimensionDefinition {
  name: string
  display_name: string
  entity_type: string
  source_field: string
  kind: 'categorical' | 'time'
  allowed_values: string[]
  description: string
}

export interface MetricView {
  view_urn: string
  display_name: string
  description: string
  metrics: string[]
  dimensions: string[]
  scopes: string[]
}

export interface OntologySnapshot {
  ontology: OntologyDocument
  versions: OntologyVersionInfo[]
  dimensions: DimensionDefinition[]
  views: MetricView[]
}

export function getOntology(): Promise<OntologySnapshot> {
  return getJson<OntologySnapshot>('/ontology')
}

export function getOntologyVersions(): Promise<OntologyVersionInfo[]> {
  return getJson<OntologyVersionInfo[]>('/ontology/versions')
}

export function getOntologyVersion(version: string): Promise<OntologyDocument> {
  return getJson<OntologyDocument>(`/ontology/versions/${encodeURIComponent(version)}`)
}

export function publishOntologyVersion(
  document: OntologyDocument,
): Promise<{ ontology: OntologyDocument; versions: OntologyVersionInfo[] }> {
  return request('/ontology/versions', {
    method: 'POST',
    body: JSON.stringify(document),
  })
}

export function getDimensions(): Promise<DimensionDefinition[]> {
  return getJson<DimensionDefinition[]>('/dimensions')
}

export function upsertDimension(
  payload: Partial<DimensionDefinition> & { name: string },
): Promise<DimensionDefinition> {
  return request('/dimensions', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function getMetricViews(): Promise<{ version: string; views: MetricView[] }> {
  return getJson<{ version: string; views: MetricView[] }>('/metric-views')
}

export function upsertMetricView(
  payload: Partial<MetricView> & { view_urn: string },
): Promise<MetricView> {
  return request('/metric-views', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function createMetricViewVersion(
  viewUrn: string,
  changes: Partial<MetricView>,
): Promise<MetricView> {
  return request(`/metric-views/${encodeURIComponent(viewUrn)}/versions`, {
    method: 'POST',
    body: JSON.stringify(changes),
  })
}

export interface QueryASTNode {
  kind: string
  [key: string]: unknown
}

export interface QueryAST {
  schema_version: string
  metric_urn: string
  entity_type: string
  nodes: QueryASTNode[]
  parameters: Record<string, unknown>
}

export interface QueryFilter {
  field: string
  value: string
  dimension: string
}

export interface JoinPathStep {
  relation: string
  from_entity: string
  to_entity: string
  left_field: string
  right_field: string
  join_type: string
}

export interface ValidationResult {
  rule_id: string
  passed: boolean
  detail: string
}

export interface IntentPlan {
  plan_id: string
  plan_hash: string
  query: string
  normalized_query: string
  action: { name: string; operation: string }
  entity_type: string
  metric_urn: string
  dimensions: string[]
  dimension_fields: Record<string, string>
  filters: QueryFilter[]
  join_path: JoinPathStep[]
  views: string[]
  matched_view: string | null
  ontology_version: string
  validations: ValidationResult[]
  ast: QueryAST
  explanation: string[]
  as_of: string
}

export interface SemanticCompileResult {
  plan: IntentPlan
  views: MetricView[]
  dimensions: DimensionDefinition[]
}

export interface SemanticQueryRow {
  group: Record<string, string>
  value: number
  event_ids: string[]
}

export interface SemanticQueryResult extends SemanticCompileResult {
  result: SemanticQueryRow[]
  provenance_ids: string[]
  masked_columns: string[]
}

export interface SemanticPlanRecord {
  plan_id: string
  query: string
  metric_urn: string
  action: Record<string, unknown>
  ontology_version: string
  created_at: string
  executions: { executed_at: string; subject: string; rows: number }[]
  plan: IntentPlan
}

export function compileSemanticQuery(payload: {
  query: string
  as_of?: string
  dimensions?: string[]
}): Promise<SemanticCompileResult> {
  return request('/semantic/compile', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function runSemanticQuery(payload: {
  query: string
  as_of?: string
  dimensions?: string[]
}): Promise<SemanticQueryResult> {
  return request('/semantic/query', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function getSemanticPlans(): Promise<SemanticPlanRecord[]> {
  return getJson<SemanticPlanRecord[]>('/semantic/plans')
}

export function getSemanticPlan(planId: string): Promise<Record<string, unknown>> {
  return getJson<Record<string, unknown>>(`/semantic/plans/${encodeURIComponent(planId)}`)
}

export function replaySemanticPlan(planId: string): Promise<SemanticQueryResult> {
  return request(`/semantic/plans/${encodeURIComponent(planId)}/replay`, {
    method: 'POST',
    body: '{}',
  })
}

export interface RetrievalProviderInfo {
  provider: string
  model: string
  dimension?: number
  endpoint_configured: boolean
  endpoint?: string
}

export interface RetrievalStatus {
  tenant: string
  event_count: number
  config_version: string
  embedding: RetrievalProviderInfo
  rerank: RetrievalProviderInfo
  hybrid: {
    keyword_weight: number
    vector_weight: number
    rerank_weight: number
    candidate_k: number
    top_k: number
    min_vector_score: number
  }
  index: {
    path: string
    documents: number
    tenants: string[]
    models: string[]
  }
  permission_prefilter: string
  quality_note: string
}

export interface RetrievalHit {
  rank: number
  doc_id: string
  tenant: string
  score: number
  keyword_score: number
  vector_score: number
  rerank_score: number
  source_id: string
  source_type: string
  entity_type: string
  entity_id: string
  semantic_tags: string[]
  event_time: string | null
  payload_ref: string
  payload_schema: string
}

export interface RetrievalSearchResult {
  query: string
  as_of: string | null
  tenant: string
  retrieval: {
    config_version: string
    embedding: RetrievalProviderInfo
    rerank: RetrievalProviderInfo
    hybrid: RetrievalStatus['hybrid']
  }
  hits: RetrievalHit[]
  counts: {
    visible_candidates: number
    hits: number
    denied_scope: number
    denied_row: number
  }
  trust_boundary: string
}

export function getRetrievalStatus(): Promise<RetrievalStatus> {
  return getJson<RetrievalStatus>('/retrieval/status')
}

export function searchRetrieval(payload: {
  query: string
  as_of?: string
  limit?: number
}): Promise<RetrievalSearchResult> {
  return request('/retrieval/search', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function reindexRetrieval(): Promise<{
  tenant: string
  indexed: number
  index: RetrievalStatus['index']
}> {
  return request('/retrieval/reindex', { method: 'POST', body: '{}' })
}

export interface VolumeRow {
  full_name: string
  namespace: string
  kind: string
  owner: string
  tags: string[]
  scopes: string[]
  file_count: number
  total_bytes: number
}

export interface VolumeFileRow {
  volume: string
  path: string
  media_type: string
  size_bytes: number
  sha256: string
  storage_ref: string
  metadata: Record<string, unknown>
  created_at: string
  created_by: string
}

export function getVolumes(): Promise<VolumeRow[]> {
  return getJson<VolumeRow[]>('/volumes')
}

export function createVolume(payload: {
  namespace: string
  owner: string
  tags?: string[]
  scopes?: string[]
}): Promise<VolumeRow> {
  return request('/volumes', { method: 'POST', body: JSON.stringify(payload) })
}

export function getVolumeFiles(fullName: string): Promise<VolumeFileRow[]> {
  return getJson<VolumeFileRow[]>(`/volumes/${encodeURIComponent(fullName)}/files`)
}

export function uploadVolumeFile(
  fullName: string,
  payload: {
    path: string
    content?: string
    content_base64?: string
    media_type?: string
    metadata?: Record<string, unknown>
  },
): Promise<VolumeFileRow> {
  return request(`/volumes/${encodeURIComponent(fullName)}/files`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

function encodeVolumePath(filePath: string): string {
  return filePath.split('/').map((part) => encodeURIComponent(part)).join('/')
}

export function deleteVolumeFile(fullName: string, filePath: string): Promise<void> {
  return request(
    `/volumes/${encodeURIComponent(fullName)}/files/${encodeVolumePath(filePath)}`,
    { method: 'DELETE' },
  )
}

export function ingestVolumeFile(
  fullName: string,
  filePath: string,
  payload: { source_type?: string; source_id?: string; scopes?: string[] },
): Promise<{
  volume: string
  path: string
  source_id: string
  source_type: string
  ingested: number
  event_ids: string[]
}> {
  return request(
    `/volumes/${encodeURIComponent(fullName)}/files/${encodeVolumePath(filePath)}/ingest`,
    { method: 'POST', body: JSON.stringify(payload) },
  )
}

// ---- 阶段 4：数据质量与治理 ----

export interface QualityTarget {
  tenant?: string | null
  source_id?: string | null
  entity_type?: string | null
  asset_ref?: string | null
}

export interface QualityRuleRow {
  rule_id: string
  name: string
  description: string
  type: string
  severity: string
  blocking: boolean
  enabled: boolean
  target: QualityTarget
  params: Record<string, unknown>
  version: number
  source: string
  source_suggestion_id: string | null
  created_by: string
  created_at: string
  updated_at: string
  tags: string[]
}

export interface QualityDriftSettings {
  default_methods: string[]
  ks: number
  psi: number
  wasserstein: number
  chi_square_p: number
  js: number
  severity: string
  auto_alert: boolean
}

export interface QualityRulesDocument {
  version: string
  fact_validity_minutes: number
  drift: QualityDriftSettings
  rules: QualityRuleRow[]
}

export interface QualityStatus {
  tenant: string
  rules: number
  rules_enabled: number
  runs: number
  profiles: number
  drift_results: number
  alerts_open: number
  alerts_acknowledged: number
  alerts_resolved: number
  active_blocks: number
  quality_facts: number
  pending_suggestions: number
}

export interface QualityFieldProfile {
  field: string
  kind: string
  count: number
  null_count: number
  distinct_count: number
  min: number | null
  max: number | null
  mean: number | null
  bins: { lower: number; upper: number; count: number }[]
  value_counts: Record<string, number>
  truncated: boolean
}

export interface QualityProfileRow {
  profile_id: string
  tenant: string
  target: QualityTarget
  as_of: string
  captured_at: string
  event_count: number
  fields: Record<string, QualityFieldProfile>
}

export interface QualityRuleResultRow {
  rule_id: string
  rule_type: string
  target: QualityTarget
  field: string | null
  status: string
  score: number | null
  event_count: number
  violating_event_ids: string[]
  metrics: Record<string, unknown>
  alert_id: string | null
  fact_id: string | null
  block_id: string | null
  message: string
}

export interface QualityRunRow {
  run_id: string
  tenant: string
  started_at: string
  finished_at: string
  as_of: string
  triggered_by: string
  rule_ids: string[]
  profile_ids: string[]
  results: QualityRuleResultRow[]
  alert_ids: string[]
  fact_ids: string[]
  block_ids: string[]
  summary: Record<string, number>
  status: string
}

export interface QualityDriftResultRow {
  drift_id: string
  tenant: string
  baseline_profile_id: string
  current_profile_id: string
  field: string
  method: string
  statistic: number
  threshold: number
  drifted: boolean
  p_value: number | null
  details: Record<string, unknown>
  created_at: string
}

export interface QualityAlertRow {
  alert_id: string
  tenant: string
  kind: string
  rule_id: string | null
  run_id: string | null
  drift_id: string | null
  field: string | null
  severity: string
  status: string
  message: string
  metrics: Record<string, unknown>
  block_id: string | null
  created_at: string
  updated_at: string
  acknowledged_by: string | null
  acknowledged_at: string | null
  resolved_by: string | null
  resolved_at: string | null
  resolution_note: string
}

export interface QualityBlockRow {
  block_id: string
  tenant: string
  rule_id: string | null
  run_id: string | null
  alert_id: string | null
  target: QualityTarget
  event_ids: string[]
  reason: string
  created_at: string
  released_at: string | null
  released_by: string | null
  active: boolean
}

export interface QualityFactRow {
  tenant: string
  fact: {
    fact_id: string
    claim: string
    value: number | null
    metric_urn: string
    valid_from: string
    valid_to: string
    provenance: string[]
    confidence: number
  }
  rule_id: string | null
  run_id: string | null
  target: QualityTarget
  status: string
  metrics: Record<string, unknown>
  created_at: string
}

export interface QualitySuggestionRow {
  suggestion_id: string
  tenant: string
  kind: string
  title: string
  description: string
  target: QualityTarget
  payload: Record<string, unknown>
  status: string
  source_run_id: string | null
  created_at: string
  decided_at: string | null
  decided_by: string | null
  decision_note: string
}

export interface QualityPiiDetection {
  field: string
  category: string
  confidence: number
  sample_count: number
  suggested_tag: string
}

export interface QualityAgentAnalysis {
  run_id: string
  tenant: string
  target: QualityTarget
  analyzed_events: number
  analyzed_assets: number
  pii_detections: QualityPiiDetection[]
  rule_suggestions: { rule: Record<string, unknown>; reason: string }[]
  metadata_suggestions: {
    asset_ref: string
    add_tags: string[]
    add_fields: Record<string, string>
  }[]
  suggestion_ids: string[]
}

export interface QualityDiagnosis {
  run_id: string
  tenant: string
  alert_id: string | null
  run_id_ref: string | null
  target: QualityTarget
  root_cause: string
  confidence: number
  evidence: string[]
  remediation: string[]
  related_alerts: string[]
  related_drifts: Record<string, unknown>[]
}

export function getQualityStatus(): Promise<QualityStatus> {
  return getJson<QualityStatus>('/quality/status')
}

export function getQualityRules(): Promise<QualityRulesDocument> {
  return getJson<QualityRulesDocument>('/quality/rules')
}

export function createQualityRule(payload: Record<string, unknown>): Promise<QualityRuleRow> {
  return request('/quality/rules', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateQualityRule(
  ruleId: string,
  payload: Record<string, unknown>,
): Promise<QualityRuleRow> {
  return request(`/quality/rules/${encodeURIComponent(ruleId)}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function deleteQualityRule(ruleId: string): Promise<void> {
  return request(`/quality/rules/${encodeURIComponent(ruleId)}`, { method: 'DELETE' })
}

export function runQualityRules(payload: {
  rule_ids?: string[]
  as_of?: string
}): Promise<QualityRunRow> {
  return request('/quality/run', { method: 'POST', body: JSON.stringify(payload) })
}

export function getQualityRuns(): Promise<QualityRunRow[]> {
  return getJson<QualityRunRow[]>('/quality/runs')
}

export function createQualityProfile(payload: {
  source_id?: string
  entity_type?: string
  asset_ref?: string
  as_of?: string
}): Promise<QualityProfileRow> {
  return request('/quality/profile', { method: 'POST', body: JSON.stringify(payload) })
}

export function getQualityProfiles(): Promise<QualityProfileRow[]> {
  return getJson<QualityProfileRow[]>('/quality/profiles')
}

export function computeQualityDrift(payload: {
  baseline_profile_id: string
  current_profile_id: string
  fields?: string[]
  methods?: string[]
  thresholds?: Record<string, number>
  alert?: boolean
}): Promise<{
  baseline_profile_id: string
  current_profile_id: string
  results: QualityDriftResultRow[]
  alerts: QualityAlertRow[]
}> {
  return request('/quality/drift', { method: 'POST', body: JSON.stringify(payload) })
}

export function getQualityAlerts(status?: string): Promise<QualityAlertRow[]> {
  const query = status ? `?status=${encodeURIComponent(status)}` : ''
  return getJson<QualityAlertRow[]>(`/quality/alerts${query}`)
}

export function updateQualityAlert(
  alertId: string,
  payload: { action: 'ack' | 'resolve' | 'reopen'; note?: string },
): Promise<QualityAlertRow> {
  return request(`/quality/alerts/${encodeURIComponent(alertId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export function getQualityBlocks(): Promise<QualityBlockRow[]> {
  return getJson<QualityBlockRow[]>('/quality/blocks')
}

export function getQualityFacts(): Promise<QualityFactRow[]> {
  return getJson<QualityFactRow[]>('/quality/facts')
}

export function analyzeQualityAgent(payload: QualityTarget): Promise<{
  analysis: QualityAgentAnalysis
  suggestions: QualitySuggestionRow[]
}> {
  return request('/quality/agent/analyze', { method: 'POST', body: JSON.stringify(payload) })
}

export function getQualitySuggestions(params?: {
  status?: string
  kind?: string
}): Promise<QualitySuggestionRow[]> {
  const query = new URLSearchParams()
  if (params?.status) query.set('status', params.status)
  if (params?.kind) query.set('kind', params.kind)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return getJson<QualitySuggestionRow[]>(`/quality/agent/suggestions${suffix}`)
}

export function acceptQualitySuggestion(
  suggestionId: string,
  note = '',
): Promise<{ suggestion: QualitySuggestionRow; applied: Record<string, unknown> }> {
  return request(`/quality/agent/suggestions/${encodeURIComponent(suggestionId)}/accept`, {
    method: 'POST',
    body: JSON.stringify({ note }),
  })
}

export function rejectQualitySuggestion(
  suggestionId: string,
  note = '',
): Promise<{ suggestion: QualitySuggestionRow; applied: null }> {
  return request(`/quality/agent/suggestions/${encodeURIComponent(suggestionId)}/reject`, {
    method: 'POST',
    body: JSON.stringify({ note }),
  })
}

export function diagnoseQualityAgent(payload: {
  alert_id?: string
  run_id?: string
}): Promise<QualityDiagnosis> {
  return request('/quality/agent/diagnose', { method: 'POST', body: JSON.stringify(payload) })
}

// ---- 阶段 5：声明式管线 / 连接器 / DAG 调度 / CI/CD Bundle ----

export interface ConnectorRow {
  connector_id: string
  name: string
  description: string
  type: 'volume' | 'file' | 'http'
  source_type: string
  config: Record<string, unknown>
  revision: number
  tags: string[]
  created_by: string
  created_at: string
  updated_at: string
}

export interface PipelineSchedule {
  cron: string
  timezone: string
  enabled: boolean
}

export interface PipelineExpectation {
  expectation_id: string
  type: string
  column?: string | null
  columns?: string[]
  params: Record<string, unknown>
  severity: 'warn' | 'fail'
  description?: string
}

export interface PipelineLayer {
  layer_id: string
  layer: 'ods' | 'dwd' | 'dws' | 'dim' | 'ads'
  description?: string
  source_layer?: string | null
  operations: Record<string, unknown>[]
  expectations: PipelineExpectation[]
}

export interface PipelineRow {
  pipeline_id: string
  name: string
  description: string
  enabled: boolean
  version: number
  source_connector: string
  schedule: PipelineSchedule | null
  depends_on: string[]
  layers: PipelineLayer[]
  tags: string[]
  created_by: string
  created_at: string
  updated_at: string
}

export interface PipelineRunRow {
  run_id: string
  tenant: string
  pipeline_id: string
  pipeline_version: number
  status: 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped'
  trigger: 'manual' | 'scheduled' | 'dag'
  logical_date: string | null
  idempotency_key: string | null
  triggered_by: string
  started_at: string
  finished_at: string | null
  layers: Array<{ layer_id: string; layer: string; source_layer: string | null; input_rows: number; output_rows: number; operations: number }>
  expectations: Array<{ expectation_id: string; layer_id: string; type: string; column: string | null; severity: string; status: string; observed: Record<string, unknown>; message: string }>
  warnings: string[]
  error: string | null
  alert_ids: string[]
  tables: Record<string, number>
  summary: Record<string, unknown>
}

export interface DagRunRow {
  dag_run_id: string
  tenant: string
  status: string
  trigger: string
  logical_date: string | null
  triggered_by: string
  started_at: string
  finished_at: string | null
  requested: string[]
  steps: Array<{ pipeline_id: string; status: string; run_id: string | null; blocked_by: string[]; error: string | null }>
  summary: Record<string, number>
}

export interface TableInfoRow {
  tenant: string
  pipeline_id: string
  layer_id: string
  layer: string
  pipeline_version: number
  run_id: string
  row_count: number
  updated_at: string
}

export interface ScheduleStatusRow {
  pipeline_id: string
  cron: string
  timezone: string
  enabled: boolean
  next_run_at: string | null
  last_slot: string | null
}

export interface BundleRow {
  bundle_id: string
  tenant: string
  label: string
  version: string
  created_at: string
  created_by: string
  manifest: { schema_version: string; checksum: string; artifact_counts: Record<string, number>; generator: string }
  content: Record<string, unknown>
}

export function getPipelineStatus(): Promise<Record<string, unknown>> {
  return getJson('/pipelines/status')
}

export function getConnectors(): Promise<{ version: string; connectors: ConnectorRow[] }> {
  return getJson('/connectors')
}

export function createConnector(payload: Record<string, unknown>): Promise<ConnectorRow> {
  return request('/connectors', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateConnector(connectorId: string, payload: Record<string, unknown>): Promise<ConnectorRow> {
  return request(`/connectors/${encodeURIComponent(connectorId)}`, { method: 'PUT', body: JSON.stringify(payload) })
}

export function deleteConnector(connectorId: string): Promise<void> {
  return request(`/connectors/${encodeURIComponent(connectorId)}`, { method: 'DELETE' })
}

export function testConnector(connectorId: string): Promise<{ connector_id: string; type: string; ok: boolean; record_count: number; fields: string[] }> {
  return request(`/connectors/${encodeURIComponent(connectorId)}/test`, { method: 'POST', body: '{}' })
}

export function getPipelines(): Promise<{ version: string; pipelines: PipelineRow[] }> {
  return getJson('/pipelines')
}

export function createPipeline(payload: Record<string, unknown>): Promise<PipelineRow> {
  return request('/pipelines', { method: 'POST', body: JSON.stringify(payload) })
}

export function updatePipeline(pipelineId: string, payload: Record<string, unknown>): Promise<PipelineRow> {
  return request(`/pipelines/${encodeURIComponent(pipelineId)}`, { method: 'PUT', body: JSON.stringify(payload) })
}

export function deletePipeline(pipelineId: string): Promise<void> {
  return request(`/pipelines/${encodeURIComponent(pipelineId)}`, { method: 'DELETE' })
}

export function runPipeline(pipelineId: string, payload: { logical_date?: string; idempotency_key?: string } = {}): Promise<PipelineRunRow> {
  return request(`/pipelines/${encodeURIComponent(pipelineId)}/run`, { method: 'POST', body: JSON.stringify(payload) })
}

export function getPipelineRuns(pipelineId?: string): Promise<PipelineRunRow[]> {
  const query = pipelineId ? `?pipeline_id=${encodeURIComponent(pipelineId)}` : ''
  return getJson(`/pipelines/runs${query}`)
}

export function getPipelineRun(runId: string): Promise<PipelineRunRow> {
  return getJson(`/pipelines/runs/${encodeURIComponent(runId)}`)
}

export function runPipelineDag(payload: { pipeline_ids?: string[]; logical_date?: string } = {}): Promise<DagRunRow> {
  return request('/pipelines/dag/run', { method: 'POST', body: JSON.stringify(payload) })
}

export function getDagRuns(): Promise<DagRunRow[]> {
  return getJson('/pipelines/dag/runs')
}

export function tickPipelineScheduler(now?: string): Promise<{ tenant: string; slot: string; due: string[]; dag_run: DagRunRow | null; executed: number }> {
  return request('/pipelines/scheduler/tick', { method: 'POST', body: JSON.stringify(now ? { now } : {}) })
}

export function getPipelineSchedulerStatus(): Promise<{ tenant: string; now: string; schedules: ScheduleStatusRow[] }> {
  return getJson('/pipelines/scheduler/status')
}

export function getPipelineTables(): Promise<TableInfoRow[]> {
  return getJson('/pipelines/tables')
}

export function getPipelineTable(pipelineId: string, layerId: string, limit = 200): Promise<{ table: TableInfoRow; rows: Record<string, unknown>[] }> {
  return getJson(`/pipelines/tables/${encodeURIComponent(pipelineId)}/${encodeURIComponent(layerId)}?limit=${limit}`)
}

export function getPipelineBundles(): Promise<BundleRow[]> {
  return getJson('/pipelines/bundles')
}

export function createPipelineBundle(payload: { label?: string; version?: string } = {}): Promise<BundleRow> {
  return request('/pipelines/bundles', { method: 'POST', body: JSON.stringify(payload) })
}

export function getPipelineBundle(bundleId: string): Promise<BundleRow> {
  return getJson(`/pipelines/bundles/${encodeURIComponent(bundleId)}`)
}

export function verifyPipelineBundle(bundleId: string): Promise<{ valid: boolean; expected_checksum: string; actual_checksum: string; issues: string[]; artifact_counts: Record<string, number>; bundle_id: string; file_path: string }> {
  return request(`/pipelines/bundles/${encodeURIComponent(bundleId)}/verify`, { method: 'POST', body: '{}' })
}

// ---- 阶段 6：多 Agent、workspace_rule、Owner 审核、四层记忆与安全加固 ----

export interface AgentRow {
  agent_id: string
  name: string
  description: string
  role: string
  workspace: string
  owner: string
  status: 'active' | 'disabled'
  allowed_tools: string[]
  scopes: string[]
  instructions: string
  tags: string[]
  revision: number
  created_by: string
  created_at: string
  updated_at: string
}

export interface AgentPipelineStepRow {
  step_id: string
  agent_id: string
  tool: string
  params: Record<string, unknown>
}

export interface AgentPipelineRow {
  pipeline_id: string
  name: string
  description: string
  workspace: string
  steps: AgentPipelineStepRow[]
  enabled: boolean
  owner: string
  revision: number
  created_by: string
  created_at: string
  updated_at: string
}

export interface AgentStepResultRow {
  step_id: string
  agent_id: string
  tool: string
  status: string
  params: Record<string, unknown>
  result: Record<string, unknown>
  result_summary: Record<string, unknown>
  error: string
  error_code: string
  duration_ms: number
  token_used: number
  fact_ids: string[]
  workspace_rules: string[]
  injection_reasons: string[]
}

export interface AgentRunRow {
  run_id: string
  tenant: string
  agent_id: string
  workspace: string
  objective: string
  actor: string
  status: string
  tool: string
  steps: AgentStepResultRow[]
  output: Record<string, unknown>
  workspace_rules: Array<Record<string, unknown>>
  workspace_rule_ids: string[]
  memory_context: Array<Record<string, unknown>>
  token_budget: number
  tokens_used: number
  error: string
  error_code: string
  circuit_state: Record<string, unknown> | null
  started_at: string
  finished_at: string
}

export interface AgentPipelineRunRow {
  pipeline_run_id: string
  tenant: string
  pipeline_id: string
  workspace: string
  objective: string
  actor: string
  params: Record<string, unknown>
  status: string
  steps: AgentStepResultRow[]
  output: Record<string, unknown>
  workspace_rules: Array<Record<string, unknown>>
  workspace_rule_ids: string[]
  memory_context: Array<Record<string, unknown>>
  token_budget: number
  tokens_used: number
  error: string
  error_code: string
  circuit_state: Record<string, unknown> | null
  started_at: string
  finished_at: string
}

export interface WorkspaceRuleRow {
  rule_id: string
  workspace: string
  title: string
  content: string
  priority: number
  enabled: boolean
  owner: string
  tags: string[]
  version: number
  revision: number
  created_by: string
  created_at: string
  updated_at: string
}

export interface ApprovalRow {
  approval_id: string
  tenant: string
  kind: 'config_change' | 'action'
  action: string
  resource_type: string
  resource_id: string
  payload: Record<string, unknown>
  reason: string
  owner: string
  requested_by: string
  requested_at: string
  status: 'pending' | 'approved' | 'rejected'
  decided_by: string | null
  decided_at: string | null
  decision_reason: string
  applied: boolean
  result: Record<string, unknown>
}

export interface ProposalResult {
  status: string
  applied: boolean
  approval: ApprovalRow | null
  agent?: AgentRow | null
  pipeline?: AgentPipelineRow | null
  rule?: WorkspaceRuleRow | null
  memory?: MemoryEntryRow | null
}

export interface MemoryEntryRow {
  memory_id: string
  tenant: string
  workspace: string
  layer: string
  session_id: string
  key: string
  content: string
  data: Record<string, unknown>
  tags: string[]
  importance: number
  ttl_seconds: number | null
  expires_at: string | null
  valid_from: string | null
  valid_to: string | null
  version: number
  supersedes: string
  created_by: string
  approved_by: string
  created_at: string
  updated_at: string
  source_run_id: string
  source_memory_id: string
  source_workspace: string
  shared_workspaces: string[]
}

export interface MemoryLayerInfo {
  layer: string
  label: string
  description: string
  default_ttl_seconds: number | null
  count: number
}

export interface MemoryStatusRow {
  tenant: string
  workspace: string
  layers: MemoryLayerInfo[]
  total: number
  checked_at: string
}

export interface CircuitStateRow {
  tenant: string
  scope: string
  open: boolean
  tripped_factors: string[]
  factors: Record<string, number>
  thresholds: Record<string, number>
  window_minutes: number
  window_start: string
  last_reset_at: string | null
  checked_at: string
}

export interface SecurityStatusRow {
  tenant: string
  config: Record<string, unknown>
  scopes: CircuitStateRow[]
  hitl_actions: string[]
  circuit?: CircuitStateRow
}

export function getAgents(): Promise<{ agents: AgentRow[]; pipelines: AgentPipelineRow[] }> {
  return getJson('/agents')
}

export function createAgent(payload: Record<string, unknown>): Promise<ProposalResult> {
  return request('/agents', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateAgent(agentId: string, payload: Record<string, unknown>): Promise<ProposalResult> {
  return request(`/agents/${encodeURIComponent(agentId)}`, { method: 'PUT', body: JSON.stringify(payload) })
}

export function deleteAgent(agentId: string): Promise<ProposalResult> {
  return request(`/agents/${encodeURIComponent(agentId)}`, { method: 'DELETE' })
}

export function runAgent(agentId: string, payload: {
  objective: string
  tool?: string
  params?: Record<string, unknown>
  token_budget?: number
  session_id?: string
}): Promise<AgentRunRow> {
  return request(`/agents/${encodeURIComponent(agentId)}/run`, {
    method: 'POST', body: JSON.stringify(payload),
  })
}

export function getAgentRuns(agentId?: string): Promise<AgentRunRow[]> {
  const query = agentId ? `?agent_id=${encodeURIComponent(agentId)}` : ''
  return getJson(`/agent-runs${query}`)
}

export function getAgentRun(runId: string): Promise<AgentRunRow> {
  return getJson(`/agent-runs/${encodeURIComponent(runId)}`)
}

export function getAgentPipelines(): Promise<AgentPipelineRow[]> {
  return getJson('/agent-pipelines')
}

export function createAgentPipeline(payload: Record<string, unknown>): Promise<ProposalResult> {
  return request('/agent-pipelines', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateAgentPipeline(pipelineId: string, payload: Record<string, unknown>): Promise<ProposalResult> {
  return request(`/agent-pipelines/${encodeURIComponent(pipelineId)}`, { method: 'PUT', body: JSON.stringify(payload) })
}

export function deleteAgentPipeline(pipelineId: string): Promise<ProposalResult> {
  return request(`/agent-pipelines/${encodeURIComponent(pipelineId)}`, { method: 'DELETE' })
}

export function runAgentPipeline(pipelineId: string, payload: {
  objective: string
  params?: Record<string, unknown>
  token_budget?: number
  session_id?: string
}): Promise<AgentPipelineRunRow> {
  return request(`/agent-pipelines/${encodeURIComponent(pipelineId)}/run`, {
    method: 'POST', body: JSON.stringify(payload),
  })
}

export function getAgentPipelineRuns(pipelineId?: string): Promise<AgentPipelineRunRow[]> {
  const query = pipelineId ? `?pipeline_id=${encodeURIComponent(pipelineId)}` : ''
  return getJson(`/agent-pipeline-runs${query}`)
}

export function getAgentPipelineRun(runId: string): Promise<AgentPipelineRunRow> {
  return getJson(`/agent-pipeline-runs/${encodeURIComponent(runId)}`)
}

export function getWorkspaceRules(): Promise<WorkspaceRuleRow[]> {
  return getJson('/workspace-rules')
}

export function createWorkspaceRule(payload: Record<string, unknown>): Promise<ProposalResult> {
  return request('/workspace-rules', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateWorkspaceRule(ruleId: string, payload: Record<string, unknown>): Promise<ProposalResult> {
  return request(`/workspace-rules/${encodeURIComponent(ruleId)}`, { method: 'PUT', body: JSON.stringify(payload) })
}

export function deleteWorkspaceRule(ruleId: string): Promise<ProposalResult> {
  return request(`/workspace-rules/${encodeURIComponent(ruleId)}`, { method: 'DELETE' })
}

export function getApprovals(status?: string): Promise<ApprovalRow[]> {
  const query = status ? `?status=${encodeURIComponent(status)}` : ''
  return getJson(`/approvals${query}`)
}

export function approveRequest(approvalId: string, reason = ''): Promise<ApprovalRow> {
  return request(`/approvals/${encodeURIComponent(approvalId)}/approve`, {
    method: 'POST', body: JSON.stringify({ reason }),
  })
}

export function rejectRequest(approvalId: string, reason = ''): Promise<ApprovalRow> {
  return request(`/approvals/${encodeURIComponent(approvalId)}/reject`, {
    method: 'POST', body: JSON.stringify({ reason }),
  })
}

export function getSecurityStatus(scope?: string): Promise<SecurityStatusRow> {
  const query = scope ? `?scope=${encodeURIComponent(scope)}` : ''
  return getJson(`/security/status${query}`)
}

export function getSecurityConfig(): Promise<Record<string, unknown>> {
  return getJson('/security/config')
}

export function getSecurityCircuit(scope: string): Promise<CircuitStateRow> {
  return getJson(`/security/circuit?scope=${encodeURIComponent(scope)}`)
}

export function resetSecurityCircuit(scope: string): Promise<CircuitStateRow> {
  return request('/security/circuit/reset', {
    method: 'POST', body: JSON.stringify({ scope }),
  })
}

export function inspectSecurityText(text: string): Promise<{
  flagged: boolean
  pattern_reasons: string[]
  structural_reasons: string[]
  risk_score: number
  reasons: string[]
}> {
  return request('/security/inspect', { method: 'POST', body: JSON.stringify({ text }) })
}

export function executeSecurityAction(payload: {
  action: string
  params?: Record<string, unknown>
  approval_id?: string
  reason?: string
}): Promise<Record<string, unknown>> {
  return request('/security/actions/execute', {
    method: 'POST', body: JSON.stringify(payload),
  })
}

export function getMemoryLayers(workspace?: string): Promise<MemoryStatusRow> {
  const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : ''
  return getJson(`/memory/layers${query}`)
}

export function getMemoryEntries(params: {
  layer?: string
  workspace?: string
  session_id?: string
  key?: string
  q?: string
  tags?: string
  as_of?: string
  limit?: number
} = {}): Promise<MemoryEntryRow[]> {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value))
  }
  const query = search.toString()
  return getJson(`/memory${query ? `?${query}` : ''}`)
}

export function writeMemoryEntry(payload: Record<string, unknown>): Promise<MemoryEntryRow | ProposalResult> {
  return request('/memory', { method: 'POST', body: JSON.stringify(payload) })
}

export function shareMemory(payload: Record<string, unknown>): Promise<ProposalResult> {
  return request('/memory/share', { method: 'POST', body: JSON.stringify(payload) })
}

export function evictMemory(payload: { workspace?: string; now?: string } = {}): Promise<{
  tenant: string
  workspace: string | null
  removed: number
  memory_ids: string[]
}> {
  return request('/memory/evict', { method: 'POST', body: JSON.stringify(payload) })
}

export function deleteMemoryEntry(memoryId: string, workspace?: string): Promise<void> {
  const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : ''
  return request(`/memory/${encodeURIComponent(memoryId)}${query}`, { method: 'DELETE' })
}

// ── 阶段 7：BI 问数与钻取 ─────────────────────────────────────

export interface BiFilterRow {
  dimension: string
  value: string
}

export interface BiPlanRow {
  plan_id: string
  plan_hash: string
  query: string
  metric_urn: string
  entity_type: string
  dimensions: string[]
  filters: Array<{ dimension: string; value: string; field?: string }>
  as_of: string
  matched_view: string | null
  views: string[]
  action: Record<string, unknown>
  explanation: string[]
  ast: Record<string, unknown>
}

export interface BiResultRow {
  group: Record<string, string>
  value: number
  event_ids: string[]
}

export interface BiAskResultRow {
  query_id: string
  question: string
  subject: string
  chart_type: string
  plan: BiPlanRow
  rows: BiResultRow[]
  filters: BiFilterRow[]
  dimensions: string[]
  available_dimensions: string[]
  provenance_ids: string[]
  masked_columns: string[]
  views: Array<{ view_urn: string; display_name: string }>
  dimension_documents: Array<{ name: string; display_name: string }>
  parent_query_id: string | null
  drill_dimension: string | null
  created_at: string
}

export interface BiQuerySummaryRow {
  query_id: string
  question: string
  subject: string
  plan_id: string
  metric_urn: string
  dimensions: string[]
  filters: BiFilterRow[]
  chart_type: string
  row_count: number
  parent_query_id: string | null
  drill_dimension: string | null
  created_at: string
}

export interface BiQueryDetailRow extends BiQuerySummaryRow {
  plan_hash: string
  as_of: string
  rows: BiResultRow[]
  provenance_ids: string[]
  masked_columns: string[]
}

export interface BiWidgetRow {
  widget_id: string
  title: string
  question: string
  dimensions: string[]
  filters: BiFilterRow[]
  as_of: string | null
  chart_type: string
  limit: number | null
}

export interface BiDashboardRow {
  dashboard_id: string
  tenant: string
  name: string
  description: string
  owner: string
  widgets: BiWidgetRow[]
  revision: number
  created_at: string
  updated_at: string
}

export interface BiWidgetResultRow {
  widget_id: string
  title: string
  chart_type: string
  plan: BiPlanRow
  rows: BiResultRow[]
  provenance_ids: string[]
  masked_columns: string[]
  available_dimensions: string[]
}

export interface BiStatusRow {
  tenant: string
  queries: number
  dashboards: number
  chart_types: string[]
  metrics: Array<{ metric_urn: string; display_name: string; entity_type: string; unit: string }>
  dimensions: Array<{ name: string; display_name: string; entity_type: string; kind: string; allowed_values: string[] }>
}

export function getBiStatus(): Promise<BiStatusRow> {
  return getJson('/bi/status')
}

export function askBi(payload: {
  question: string
  dimensions?: string[]
  filters?: BiFilterRow[]
  as_of?: string
  chart_type?: string
  limit?: number
}): Promise<BiAskResultRow> {
  return request('/bi/ask', { method: 'POST', body: JSON.stringify(payload) })
}

export function getBiQueries(limit = 50): Promise<{ queries: BiQuerySummaryRow[] }> {
  return getJson(`/bi/queries?limit=${limit}`)
}

export function getBiQuery(queryId: string): Promise<BiQueryDetailRow> {
  return getJson(`/bi/queries/${encodeURIComponent(queryId)}`)
}

export function drillBi(
  queryId: string,
  payload: { dimension: string; row?: Record<string, string>; filters?: BiFilterRow[]; chart_type?: string; limit?: number },
): Promise<BiAskResultRow> {
  return request(`/bi/queries/${encodeURIComponent(queryId)}/drill`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function getBiDashboards(): Promise<{ dashboards: BiDashboardRow[] }> {
  return getJson('/bi/dashboards')
}

export function createBiDashboard(payload: {
  name: string
  description?: string
  widgets: Array<Record<string, unknown>>
}): Promise<BiDashboardRow> {
  return request('/bi/dashboards', { method: 'POST', body: JSON.stringify(payload) })
}

export function updateBiDashboard(
  dashboardId: string,
  payload: { name?: string; description?: string; widgets?: Array<Record<string, unknown>> },
): Promise<BiDashboardRow> {
  return request(`/bi/dashboards/${encodeURIComponent(dashboardId)}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })
}

export function deleteBiDashboard(dashboardId: string): Promise<void> {
  return request(`/bi/dashboards/${encodeURIComponent(dashboardId)}`, { method: 'DELETE' })
}

export function refreshBiDashboard(dashboardId: string): Promise<{
  dashboard: BiDashboardRow
  results: BiWidgetResultRow[]
}> {
  return request(`/bi/dashboards/${encodeURIComponent(dashboardId)}/refresh`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}
