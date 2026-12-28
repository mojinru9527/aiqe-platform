import { resolveApiUrl } from '@/api/baseUrl'
import client from '@/api/client'

export type UnifiedRunStatus =
  | 'QUEUED'
  | 'RUNNING'
  | 'PAUSED'
  | 'AWAITING_CONFIRM'
  | 'AWAITING_CLARIFICATION'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED'

export type InterveneAction = 'pause' | 'resume' | 'cancel' | 'confirm' | 'clarify' | 'steer'

export interface UnifiedRunSummary {
  run_id: string
  title: string
  pack_slug: string
  version_id?: string | null
  environment: string
  mode: string
  status: UnifiedRunStatus | string
  release_verdict?: string
  step_count: number
  passed_count?: number
  failed_count: number
  blocked_count?: number
  created_at?: string | null
  updated_at?: string | null
}

export interface UnifiedRunEvent {
  seq: number
  run_id: string
  event_type: string
  timestamp: string
  step_index?: number | null
  payload: Record<string, unknown>
}

export interface UnifiedRunStepRecord {
  id?: string
  step_index: number
  step_id: string
  status: string
  thought?: string
  action?: Record<string, unknown>
  observation?: Record<string, unknown>
  assertions?: Array<{ label?: string; expected?: unknown; actual?: unknown; passed?: boolean; status?: string; source?: string }>
  screenshot_path?: string
  duration_ms?: number
}

export interface UnifiedRunArtifact {
  id: string
  step_id?: string
  sha256?: string
  name?: string
  kind?: string
  mime_type?: string
  path?: string
}

export interface UnifiedRunClarification {
  question_id: string
  prompt: string
  options: string[]
  blocking: boolean
  resolved: boolean
  answer?: unknown
}

export interface UnifiedRunSnapshot {
  can_crystallize?: boolean
  run_id: string
  pack_slug: string
  environment: string
  version_id?: string | null
  status: UnifiedRunStatus | string
  session: {
    instruction?: string
    state?: string
    risk_level?: string
    client_targets?: string[]
    sub_goals?: Array<{ sub_goal_id: string; title: string; mode: string; target_ref: string; risk_level?: string }>
    clarifications?: UnifiedRunClarification[]
    findings?: Array<Record<string, unknown>>
    [key: string]: unknown
  }
  steps: UnifiedRunStepRecord[]
  events: UnifiedRunEvent[]
  artifacts: UnifiedRunArtifact[]
  report?: {
    release_verdict?: string
    summary?: { total_sub_goals?: number; passed?: number; failed?: number; blocked?: number }
    findings?: Array<Record<string, unknown>>
    sub_goal_results?: Array<Record<string, unknown>>
    learning?: { id?: string; title: string; kind: string }[]
  } | null
  stream_url: string
}

export interface UnifiedRunCreatePayload {
  parent_run_id?: string
  pack_slug: string
  instruction?: string
  version_id?: string
  revision_id?: string
  case_ids?: string[]
  environment?: string
  client_targets?: string[]
  attachments?: Array<Record<string, unknown>>
  sync_mode?: boolean
}

export interface QaHealthSummary {
  environment: string
  target_url: string
  env_status: 'healthy' | 'degraded' | 'unreachable' | 'configured' | 'unknown' | string
  env_latency_ms: number
  online_devices: number
  llm_ready: boolean
  llm_verified?: boolean
  ai_health?: { status: string; kind?: string; message?: string; checked_at?: string | null }
  vlm_ready: boolean
  model_name: string
}

export interface MobileDeviceItem {
  device_id: string
  platform: string
  model: string
  os_version?: string
  browser_name?: string
  browser_version?: string
  connection_mode?: string
  status: string
  real_device?: boolean
  setup_hints?: string[]
}

export interface PackExtensionsData {
  pack_slug: string
  extra_systems: Record<string, Record<string, string>>
  custom_probes: Array<{
    probe_id: string
    title: string
    description: string
    risk_level: string
    timeout_seconds: number
    tags: string[]
  }>
  cross_checks: Array<{
    check_id: string
    title: string
    description: string
    environment: string
    compare_mode: string
    source_count: number
    systems: string[]
  }>
}

export interface CrystallizeResult {
  compiled_case_id: string
  suite_id: string
  name: string
  step_count: number
  yaml_spec: string
  promoted: boolean
}

export const createUnifiedRun = (body: UnifiedRunCreatePayload) =>
  client.post<unknown, UnifiedRunSnapshot & { run_id: string; status: string }>('/qa-agent/v2/runs', body)

export const listUnifiedRuns = (params?: { pack_slug?: string; version_id?: string; limit?: number }) =>
  client.get<unknown, { total: number; items: UnifiedRunSummary[] }>('/qa-agent/v2/runs', { params })

export const getUnifiedRun = (runId: string) =>
  client.get<unknown, UnifiedRunSnapshot>(`/qa-agent/v2/runs/${runId}`)

export const interveneUnifiedRun = (
  runId: string,
  body: { action: InterveneAction; payload?: Record<string, unknown>; sync_mode?: boolean },
) => client.post<unknown, { run_id: string; status: string; action?: string }>(`/qa-agent/v2/runs/${runId}/intervene`, body)

export const crystallizeUnifiedRun = (
  runId: string,
  body?: { suite_id?: string; name?: string; description?: string; promote_to_pack?: boolean },
) => client.post<unknown, CrystallizeResult>(`/qa-agent/v2/runs/${runId}/crystallize`, body || {}, { suppressErrorToast: true } as never)

export interface RunFeedbackResult {
  session_id: string
  version_id?: string | null
  pack_slug: string
  applied_count: number
  items: Array<{ id: string; item_type: string; title: string; applied_by: string; applied_at?: string }>
}

export const submitUnifiedRunFeedback = (
  runId: string,
  body?: { items?: Array<{ item_type?: string; title: string; payload?: Record<string, unknown> }>; version_id?: string },
) => client.post<unknown, RunFeedbackResult>(`/qa-agent/v2/runs/${runId}/feedback`, body || {}, { suppressErrorToast: true } as never)

export const getQaHealthSummary = (params?: { pack_slug?: string; environment?: string; probe_env?: boolean }) =>
  client.get<unknown, QaHealthSummary>('/qa-agent/health-summary', { params, suppressErrorToast: true } as never)

export const listQaDevices = () =>
  client.get<unknown, { desktop_client: MobileDeviceItem; devices: MobileDeviceItem[]; summary: { total: number; ready: number; android: number; ios: number } }>(
    '/qa-agent/devices',
    { suppressErrorToast: true } as never,
  )

export const buildArtifactUrl = (runId: string, artifactId: string): string =>
  resolveApiUrl(`qa-agent/v2/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifactId)}`)

export const probeQaDevice = (deviceId: string, testUrl = 'about:blank') =>
  client.post<unknown, Record<string, unknown>>(`/qa-agent/devices/${encodeURIComponent(deviceId)}/probe`, { test_url: testUrl })

export const registerRemoteQaDevice = (body: {
  device_id: string
  platform: 'android' | 'ios'
  remote_url: string
  model?: string
  os_version?: string
  browser_version?: string
}) => client.post<unknown, MobileDeviceItem>('/qa-agent/devices/remote', body)

export const getPackExtensions = (slug: string) =>
  client.get<unknown, PackExtensionsData>(`/qa-agent/packs/${encodeURIComponent(slug)}/extensions`, { suppressErrorToast: true } as never)

export const runPackProbe = (slug: string, probeId: string, body?: { environment?: string; version_id?: string }) =>
  client.post<unknown, UnifiedRunSnapshot & { run_id: string; status: string }>(
    `/qa-agent/packs/${encodeURIComponent(slug)}/probes/${encodeURIComponent(probeId)}/run`,
    body || {},
  )

export const runCrossSystemCheck = (body: {
  pack_slug: string
  check_id?: string
  inline_spec?: Record<string, unknown>
  environment?: string
  version_id?: string
}) => client.post<unknown, UnifiedRunSnapshot & { run_id: string; status: string }>('/qa-agent/v2/cross-system-check', body)
