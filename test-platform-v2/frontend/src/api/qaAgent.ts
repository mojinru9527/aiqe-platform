import client from './client'
import { API_BASE_URL } from './baseUrl'

export interface QaRiskPolicy {
  l0_auto_run: boolean
  l1_require_template_approval: boolean
  l1_require_teardown: boolean
  l2_require_human_confirm: boolean
  forbid_prod_writes: boolean
}

export interface QaTargetBoundary {
  allowed_origins: string[]
  prod_origins: string[]
  denied_paths: string[]
  allowed_read_post_paths: string[]
  allow_private_cidrs?: string[]
  admin_read_menu_paths?: string[]
  max_response_bytes: number
  default_headers: Record<string, string>
}

export interface QaSuiteSummary {
  suite_id: string
  template_hash?: string
  name: string
  description: string
  category: string
  risk_level: 'L0' | 'L1' | 'L2'
  environment: string
  step_count: number
  tags: string[]
}

export interface QaNewsSite {
  site: string
  label: string
  node: string
  sports: string[]
  locale: string
}

export type QaBusinessTargets = Record<string, string | string[]>

export interface QaPackSummary {
  slug: string
  display_name: string
  description: string
  platforms: string[]
  environments: Record<string, { name: string; is_production: boolean; web_url: string; api_url: string; api_pin_digest?: string; api_probe_path?: string; admin_url: string; swagger_url?: string; extra_urls?: Record<string, string> }>
  risk_policy: QaRiskPolicy
  target_boundary: QaTargetBoundary
  suite_count: number
  suites: QaSuiteSummary[]
  news_sites?: QaNewsSite[]
  native_news_nodes?: Partial<Record<'android' | 'ios', string>>
  db_bound: boolean
}

export interface QaPackNotifications {
  enabled: boolean
  channel: string
  webhook_url: string
  robot_code?: string
  user_ids?: string
  open_conversation_id?: string
  notify_on_fail_only: boolean
}

export interface QaPackDetail extends QaPackSummary {
  auth_profiles: Array<{
    name: string
    kind: string
    login_url: string
    logout_url: string
    verify_url?: string
    method?: string
    headers?: Record<string, string>
    payload_template?: Record<string, unknown>
    token_path?: string
    token_header?: string
    token_prefix?: string
    cleanup_required: boolean
    secret_ref: string
  }>
  configured_secret_keys?: string[]
  account_leases?: QaAccountLease[]
  resolvers: Array<{ name: string; kind: string; url: string; bind_fields: Record<string, string> }>
  sources: {
    openapi_files: string[]
    swagger_urls: string[]
    lanhu_project: string
    knowledge_docs: string[]
    business_rules: Array<{ id: string; title: string; detail: string }>
  }
  notifications?: QaPackNotifications
  suite_details: Record<string, QaSuiteSummary & { yaml: string; steps: Array<{ id: string; title: string; kind: string; platform: string; risk_level: string }> }>
}

export interface QaRunAssertion {
  kind: string
  path: string
  expected: unknown
  actual: unknown
  status: string
  error: string
  oracle_ref?: string
  scope?: Record<string, unknown>
  role?: string
  ref?: string
  observed_ms?: number
}

export interface QaRunCase {
  case_id: string
  title: string
  kind: string
  platform: string
  outcome: 'PASS' | 'FAIL' | 'BLOCKED' | 'NOT_RUN'
  error_code?: string
  reasons: string[]
  assertions: QaRunAssertion[]
  artifact_ids: string[]
  duration_ms: number
  detail?: Record<string, unknown>
}

export interface QaArtifact {
  id: string
  step_id: string
  name: string
  kind: string
  mime_type: string
  sha256: string
  size_bytes: number
}

export interface QaDiagnosis {
  root_cause_category: string
  severity: string
  summary: string
  visual_findings: string[]
  evidence_analysis: string
  reproduction_steps: string[]
  locator_self_heal_diff: string
  evidence_refs?: string[]
  baseline_pass_run_id?: string | null
  defect_draft?: {
    title: string
    severity: string
    description: string
    reproduction_steps: string[]
  } | null
  human_review_required: boolean
  model_meta?: { provider: string; model: string; multimodal_used?: boolean; screenshot_count?: number; baseline_compared?: boolean }
}

export interface QaReactTraceStep {
  turn: number
  thought: string
  action: string
  args?: Record<string, unknown>
  status: string
  duration_ms?: number
  artifact_ids?: string[]
  observation_summary?: string
}

export interface QaKnowledgeOverview {
  pack_slug: string
  display_name: string
  api_catalog_total: number
  api_services: Record<string, number>
  business_rule_count: number
  knowledge_files: Array<{ name: string; size_chars: number; preview: string }>
}

export interface QaRunProgress {
  current_step?: string
  completed_steps?: number
  total_steps?: number
  percent?: number
  cancel_requested?: boolean
  latest_screenshot_artifact_id?: string
  react_trace?: QaReactTraceStep[]
}

export interface QaRunRecord {
  id: string
  project_id: number
  pack_slug: string
  suite_id: string
  suite_name: string
  mode: string
  environment: string
  risk_level: 'L0' | 'L1' | 'L2'
  approval_status: string
  status: string
  outcome: string
  total_cases: number
  passed_cases: number
  failed_cases: number
  blocked_cases: number
  summary: Record<string, unknown>
  cases: QaRunCase[]
  artifacts: QaArtifact[]
  progress?: QaRunProgress
  diagnosis?: QaDiagnosis | null
  started_at?: string | null
  finished_at?: string | null
  created_at?: string | null
}

export interface QaPreflightCheck {
  name: string
  ok: boolean
  severity: 'BLOCKER' | 'WARN' | 'INFO' | string
  detail: string
  url?: string
  http_status?: number
  latency_ms?: number
}

export interface QaPreflightResult {
  pack_slug: string
  environment: string
  status: 'READY' | 'DEGRADED' | 'BLOCKED' | string
  ok: boolean
  checks: QaPreflightCheck[]
  unblock_actions: string[]
}

export interface QaProjectSources {
  endpoints: Array<{ id?: number; method: string; path: string; summary?: string; name?: string }>
  requirements: Array<{ id: number; title: string; created_at?: string | null }>
  lanhu_jobs: Array<{ id: number; name: string; status: string }>
}

export interface QaAccountLease {
  id: string
  project_id: number
  pack_slug: string
  role: string
  account_label: string
  secret_ref: string
  status: 'FREE' | 'LEASED' | 'QUARANTINED' | string
  holder_run_id?: string | null
  fencing_token: number
  leased_until?: string | null
  last_logout_verified: boolean
  quarantine_reason: string
}

export interface QaSchedule {
  id: string
  project_id: number
  pack_slug: string
  suite_id: string
  name: string
  environment: string
  interval_minutes: number
  enabled: boolean
  risk_level: 'L0' | 'L1' | 'L2' | string
  approved_template_hash: string
  max_runs: number
  total_runs: number
  last_run_id?: string | null
  last_run_at?: string | null
  next_run_at?: string | null
  created_at?: string | null
}

export interface QaCompiledCase {
  id: string
  pack_slug: string
  source_type: string
  source_ref: string
  goal: string
  yaml_spec: string
  parsed_spec: Record<string, unknown>
  model_meta: Record<string, unknown>
  sandbox_run_id?: string | null
  sandbox_status: string
  sandbox_summary: Record<string, unknown>
  status: string
  promoted_suite_id?: string | null
  review_note: string
  created_at?: string | null
}

export interface SwaggerDiffResult {
  baseline_total: number
  candidate_total: number
  added_count: number
  modified_count: number
  removed_count: number
  added: Array<{ method: string; path: string; summary: string; side_effect: string; suggested_risk: string }>
  modified: Array<{ method: string; path: string; summary: string; changes: string[]; side_effect: string }>
  removed: Array<{ method: string; path: string; summary: string }>
}

export function fetchQaPacks(signal?: AbortSignal): Promise<QaPackSummary[]> {
  return client.get('/qa-agent/packs', { signal })
}

export function fetchQaPackDetail(slug: string, signal?: AbortSignal): Promise<QaPackDetail> {
  return client.get(`/qa-agent/packs/${encodeURIComponent(slug)}`, { signal })
}

export function upsertQaPack(payload: Record<string, unknown>): Promise<QaPackDetail> {
  return client.post('/qa-agent/packs', payload)
}

export function saveQaPackSuite(slug: string, yaml_spec: string): Promise<{ pack_slug: string; suite_id: string; name: string; yaml: string }> {
  return client.post(`/qa-agent/packs/${encodeURIComponent(slug)}/suites`, { yaml_spec })
}

export function launchQaRun(payload: {
  pack_slug: string
  suite_id: string
  environment?: string
  human_confirmed?: boolean
  template_hash?: string
  mode?: string
  async_mode?: boolean
  extra_vars?: QaBusinessTargets
  client_target?: string
}): Promise<QaRunRecord> {
  return client.post('/qa-agent/runs', payload)
}

export function fetchQaRuns(params?: { pack_slug?: string; suite_id?: string; run_ids?: string; limit?: number }, signal?: AbortSignal): Promise<QaRunRecord[]> {
  return client.get('/qa-agent/runs', { params, signal })
}

export function fetchQaRunDetail(runId: string, signal?: AbortSignal): Promise<QaRunRecord> {
  return client.get(`/qa-agent/runs/${encodeURIComponent(runId)}`, { signal })
}

export function qaArtifactUrl(runId: string, artifactId: string): string {
  return `${API_BASE_URL.replace(/\/$/, '')}/qa-agent/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifactId)}`
}

export function diagnoseQaRun(runId: string, caseId?: string): Promise<QaDiagnosis> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/diagnose`, { case_id: caseId ?? null })
}

export function createDefectFromQaRun(
  runId: string,
  payload: {
    title: string
    description: string
    severity: string
    reproduction_steps?: string[]
    evidence_refs?: string[]
    human_confirmed: boolean
  },
): Promise<{ id: number; defect_id: string; title: string }> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/create-defect`, payload)
}

export function computeSwaggerDiff(baseline_text: string, candidate_text: string): Promise<SwaggerDiffResult> {
  return client.post('/qa-agent/compile/diff', { baseline_text, candidate_text })
}

export function compileQaCase(payload: {
  pack_slug: string
  goal: string
  source_type?: string
  source_ref?: string
  endpoint_ids?: number[]
  inline_endpoints?: unknown[]
  requirement_text?: string
  requirement_id?: number
  lanhu_job_id?: number
  target_page_url?: string
  allow_deterministic_fallback?: boolean
}): Promise<QaCompiledCase> {
  return client.post('/qa-agent/compile', payload)
}

export function fetchCompiledCases(packSlug?: string, signal?: AbortSignal): Promise<QaCompiledCase[]> {
  return client.get('/qa-agent/compiled', { params: packSlug ? { pack_slug: packSlug } : undefined, signal })
}

export function sandboxRunCompiledCase(caseId: string, yaml_override?: string): Promise<{ compiled: QaCompiledCase; run: QaRunRecord }> {
  return client.post(`/qa-agent/compiled/${encodeURIComponent(caseId)}/sandbox`, { yaml_override: yaml_override ?? null })
}

export function promoteCompiledCase(caseId: string, payload: { review_note?: string; yaml_override?: string }): Promise<QaCompiledCase> {
  return client.post(`/qa-agent/compiled/${encodeURIComponent(caseId)}/promote`, payload)
}

export function preflightQaPack(slug: string, environment = 'test'): Promise<QaPreflightResult> {
  return client.post(`/qa-agent/packs/${encodeURIComponent(slug)}/preflight`, { environment })
}

export function cancelQaRun(runId: string): Promise<QaRunRecord> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/cancel`)
}

export function exportQaRunMarkdown(runId: string): Promise<{ run_id: string; filename: string; markdown: string }> {
  return client.get(`/qa-agent/runs/${encodeURIComponent(runId)}/export-markdown`)
}

export function launchQaExplore(payload: {
  pack_slug: string
  start_url?: string | null
  environment?: string
  max_pages?: number
}): Promise<QaRunRecord> {
  return client.post('/qa-agent/explore', payload)
}

export function crystallizeQaExplore(
  runId: string,
  payload: { suite_id?: string | null; suite_name?: string | null; save_to_pack?: boolean },
): Promise<{ suite_id: string; name: string; yaml: string; saved: boolean }> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/crystallize`, payload)
}

export function applyQaSelfHeal(
  runId: string,
  payload: { case_id: string; old_selector?: string; new_selector: string; verify_run?: boolean; adopt?: boolean },
): Promise<{ diff: string | Record<string, unknown>; patched_yaml: string; verification_run?: QaRunRecord | null; adopted: boolean }> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/self-heal`, payload)
}

export function fetchQaSources(packSlug?: string, signal?: AbortSignal): Promise<QaProjectSources> {
  return client.get('/qa-agent/sources', { params: packSlug ? { pack_slug: packSlug } : undefined, signal })
}

export function fetchQaAccounts(packSlug?: string, signal?: AbortSignal): Promise<QaAccountLease[]> {
  return client.get('/qa-agent/accounts', { params: packSlug ? { pack_slug: packSlug } : undefined, signal })
}

export function registerQaAccount(payload: {
  pack_slug: string
  role: string
  account_label: string
  secret_ref: string
}): Promise<QaAccountLease> {
  return client.post('/qa-agent/accounts', payload)
}

export function unlockQaAccount(leaseId: string, note: string): Promise<QaAccountLease> {
  return client.post(`/qa-agent/accounts/${encodeURIComponent(leaseId)}/unlock`, { note })
}

export function fetchQaSchedules(packSlug?: string, signal?: AbortSignal): Promise<QaSchedule[]> {
  return client.get('/qa-agent/schedules', { params: packSlug ? { pack_slug: packSlug } : undefined, signal })
}

export function createQaSchedule(payload: {
  pack_slug: string
  suite_id: string
  name?: string
  environment?: string
  interval_minutes?: number
  max_runs?: number
  human_confirmed?: boolean
  template_hash?: string
}): Promise<QaSchedule> {
  return client.post('/qa-agent/schedules', payload)
}

export function toggleQaSchedule(scheduleId: string, enabled: boolean): Promise<QaSchedule> {
  return client.post(`/qa-agent/schedules/${encodeURIComponent(scheduleId)}/toggle`, { enabled })
}

export function triggerQaSchedule(scheduleId: string): Promise<{ schedule: QaSchedule; run: QaRunRecord }> {
  return client.post(`/qa-agent/schedules/${encodeURIComponent(scheduleId)}/trigger`)
}

export interface QaNlPlan {
  plan_digest?: string
  intent: string
  summary: string
  plan_steps: string[]
  selected_suite_ids: string[]
  explore_url: string
  explore_max_pages: number
  risk_level: string
  requires_confirm: boolean
  ai_used?: boolean
  model?: string
  review?: string[]
  knowledge_refs?: string[]
  knowledge_hints?: Array<{ title: string; source: string; chunk_type: string; score: number; snippet: string }>
  recommended_client_target?: string
  targets?: QaBusinessTargets
  coverage?: string
}

export function nlDispatchQa(payload: {
  pack_slug: string
  instruction: string
  execute?: boolean
  plan_digest?: string
  human_confirmed?: boolean
  async_mode?: boolean
  client_target?: string
}): Promise<{ plan: QaNlPlan; executed: boolean; requires_confirm: boolean; runs: QaRunRecord[] }> {
  return client.post('/qa-agent/nl-dispatch', payload)
}

export function proposeQaSelfHeal(
  runId: string,
  payload: { case_id: string; old_selector?: string },
): Promise<{
  case_id: string
  old_selector: string
  new_selector: string
  confidence: number
  rationale: string
  ai_used: boolean
  dom_candidates_count: number
  diff_preview: Record<string, unknown>
}> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/self-heal/propose`, payload)
}

export function retestQaRun(runId: string): Promise<{
  run: QaRunRecord
  round_diff: {
    retest_of: string
    original_outcome: string
    retest_outcome: string
    targeted_failed_count: number
    fixed_cases: string[]
    still_failing: string[]
    newly_failed: string[]
  }
}> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/retest`)
}

export function markQaKnownIssue(
  runId: string,
  payload: { case_id: string; reason: string; ttl_days?: number },
): Promise<{ id: number; pattern: string; reason: string; status: string; expires_at: string }> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/mark-known-issue`, payload)
}

export function trialQaStep(slug: string, suiteId: string, stepId: string): Promise<QaRunRecord> {
  return client.post(
    `/qa-agent/packs/${encodeURIComponent(slug)}/suites/${encodeURIComponent(suiteId)}/steps/${encodeURIComponent(stepId)}/trial`,
  )
}

export function upsertQaBusinessRule(
  slug: string,
  payload: { rule_id?: string; title: string; detail: string },
): Promise<Array<{ id: string; title: string; detail: string }>> {
  return client.post(`/qa-agent/packs/${encodeURIComponent(slug)}/business-rules`, payload)
}

export function deleteQaBusinessRule(
  slug: string,
  ruleId: string,
): Promise<Array<{ id: string; title: string; detail: string }>> {
  return client.delete(`/qa-agent/packs/${encodeURIComponent(slug)}/business-rules/${encodeURIComponent(ruleId)}`)
}

export function updateQaIntegrations(
  slug: string,
  payload: { lanhu_project?: string; notifications?: QaPackNotifications },
): Promise<QaPackDetail> {
  return client.post(`/qa-agent/packs/${encodeURIComponent(slug)}/integrations`, payload)
}

export function testQaNotify(slug: string): Promise<{ sent: boolean; status_code?: number; channel?: string; detail?: string; reason?: string }> {
  return client.post(`/qa-agent/packs/${encodeURIComponent(slug)}/test-notify`)
}

export function launchQaAgentTask(payload: {
  pack_slug: string
  instruction: string
  environment?: string
  async_mode?: boolean
  client_target?: string
}): Promise<QaRunRecord> {
  return client.post('/qa-agent/agent-task', payload)
}

export interface QaMobileDevice {
  device_id: string
  platform: 'desktop' | 'android' | 'ios' | string
  client_kind: 'desktop_chromium' | 'android_real_chrome' | 'ios_real_safari' | string
  browser_name: string
  browser_version?: string
  model: string
  brand?: string
  os_version?: string
  connection_mode?: string
  status: 'ready' | 'needs_setup' | 'busy' | 'offline' | string
  real_device: boolean
  busy_by?: string
  setup_hints?: string[]
  capabilities?: Record<string, unknown>
}

export interface QaMobileDeviceList {
  desktop_client: QaMobileDevice
  devices: QaMobileDevice[]
  summary: { total: number; ready: number; android: number; ios: number }
}

export interface QaMobileDeviceProbeResult {
  device_id: string
  ok: boolean
  status: string
  elapsed_ms?: number
  final_url?: string
  title?: string
  has_screenshot?: boolean
  mobile_checks?: Record<string, unknown>
  client_evidence?: Record<string, unknown>
  message: string
  setup_hints?: string[]
}

export function fetchQaMobileDevices(signal?: AbortSignal): Promise<QaMobileDeviceList> {
  return client.get('/qa-agent/devices', { signal })
}

export function probeQaMobileDevice(
  deviceId: string,
  testUrl = 'about:blank',
): Promise<QaMobileDeviceProbeResult> {
  return client.post(`/qa-agent/devices/${encodeURIComponent(deviceId)}/probe`, { test_url: testUrl })
}

export function fetchQaKnowledgeOverview(slug: string, signal?: AbortSignal): Promise<QaKnowledgeOverview> {
  return client.get(`/qa-agent/packs/${encodeURIComponent(slug)}/knowledge-overview`, { signal })
}

export function syncQaLanhu(slug: string): Promise<{ pack_slug: string; lanhu_project: string; synced_job_count: number; jobs: Array<{ id: number; name: string; status: string }> }> {
  return client.get(`/qa-agent/packs/${encodeURIComponent(slug)}/sync-lanhu`)
}

export interface QaRequirementTestPoint {
  id: string
  category: 'positive' | 'negative' | 'boundary' | 'permission' | 'cross_end_ui' | string
  title: string
  method: 'api' | 'browser' | 'hybrid' | string
  target_hint: string
  expected: string
  requires_auth: boolean
  selected: boolean
}

export interface QaRequirementPlan {
  pack_slug: string
  display_name: string
  requirement_summary: string
  risk_level: string
  test_points: QaRequirementTestPoint[]
  ambiguities: string[]
  recommended_instruction: string
  ai_used?: boolean
  model?: string
}

export function planQaRequirement(payload: {
  pack_slug: string
  requirement_text: string
  requirement_id?: number
  lanhu_job_id?: number
}): Promise<QaRequirementPlan> {
  return client.post('/qa-agent/requirement-plan', payload)
}

export function crystallizeQaAgentRun(
  runId: string,
  payload?: {
    suite_id?: string
    name?: string
    description?: string
    promote_to_pack?: boolean
  },
): Promise<{
  compiled_case_id: string
  suite_id: string
  name: string
  step_count: number
  teardown_count: number
  risk_level: string
  yaml: string
  promoted: boolean
}> {
  return client.post(`/qa-agent/runs/${encodeURIComponent(runId)}/crystallize-agent`, payload ?? {})
}
