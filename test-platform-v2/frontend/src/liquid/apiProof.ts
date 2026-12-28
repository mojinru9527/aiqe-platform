import client from '@/api/client'
import type { QaPackDetail } from '@/api/qaAgent'
import type {
  AcceptanceReportData,
  EvalCaseRow,
  EvalExecuteResultData,
  EvalSuiteRevisionData,
  ImportedDocResult,
  SandboxProbeResultData,
  VersionReadinessData,
} from './types'

export const importOnboardingDoc = (body: {
  filename?: string
  content?: string
  openapi_url?: string
  allow_private?: boolean
}) => client.post<unknown, ImportedDocResult>('/qa-agent/onboarding/import-doc', body)

export const completeOnboarding = (body: {
  mode: 'create' | 'supplement'
  slug: string
  display_name: string
  version_code: string
  version_id?: string
  urls: Record<string, string>
  api_probe_path?: string
  prod_url: string
  allow_private: boolean
  bearer_token?: string
  denied_paths: string[]
  documents: ImportedDocResult['documents']
  endpoints: ImportedDocResult['endpoints']
  routes: Array<{ path: string }>
  controls: Array<{ selector: string }>
  xhr_hints?: string[]
  rules: ImportedDocResult['rules']
}) => client.post<unknown, {
  pack: QaPackDetail
  version: { id: string; version_code: string }
  counts: { endpoints: number; rules: number; pages: number }
}>('/qa-agent/onboarding/complete', body)

export const upsertQaPack = (body: {
  slug: string
  display_name: string
  description?: string
  platforms?: string[]
  environments?: Record<string, unknown>
  target_boundary?: Record<string, unknown>
  auth_profiles?: Array<Record<string, unknown>>
  sources?: Record<string, unknown>
  ui_map?: Record<string, unknown>
  secret_values?: Record<string, string>
}) => client.post<unknown, QaPackDetail>('/qa-agent/packs', body)

export const updatePackSafety = (
  packSlug: string,
  body: {
    denied_paths?: string[]
    allowed_origins?: string[]
    auth_profiles?: Array<Record<string, unknown>>
    secret_values?: Record<string, string>
  },
) => client.put<unknown, QaPackDetail>(`/qa-agent/packs/${packSlug}/safety`, body)

export const runStandaloneSandboxProbe = (body: {
  pack_slug: string
  environment?: string
  code: string
  timeout_seconds?: number
  version_id?: string
}) => client.post<unknown, SandboxProbeResultData>('/qa-agent/sandbox-probe', body)

export const reviewEvalRevision = (revisionId: string, body: { note?: string }) =>
  client.post<unknown, EvalSuiteRevisionData>(`/qa-agent/eval-revisions/${revisionId}/review`, body)

export const executeEvalRevision = (
  revisionId: string,
  body: {
    mode?: 'incremental' | 'full'
    case_ids?: string[]
    environment?: string
    target_url?: string
    version_id?: string
  },
) => client.post<unknown, EvalExecuteResultData>(`/qa-agent/eval-revisions/${revisionId}/execute`, body)

export const manualVerifyEvalCase = (
  revisionId: string,
  caseId: string,
  body: {
    status: 'MANUAL_PASS' | 'MANUAL_FAIL' | 'PENDING_BACKEND'
    evidence_note?: string
    screenshot_ref?: string
  },
) =>
  client.post<unknown, { revision: EvalSuiteRevisionData; case: EvalCaseRow }>(
    `/qa-agent/eval-revisions/${revisionId}/cases/${caseId}/manual-verify`,
    body,
  )

export const getVersionReadiness = (versionId: string) =>
  client.get<unknown, VersionReadinessData>(`/qa-agent/versions/${versionId}/readiness`)

export const getVersionAcceptanceReport = (versionId: string) =>
  client.get<unknown, AcceptanceReportData>(`/qa-agent/versions/${versionId}/acceptance-report`)
