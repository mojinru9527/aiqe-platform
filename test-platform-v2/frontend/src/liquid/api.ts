import client from '@/api/client'
import type { ProdWriteMode } from './store'
import type {
  AdversarialPlaybookItem,
  DefectLedgerEntry,
  EvalSuiteRevisionData,
  HealProposalRecord,
  OnboardingDiscoverResult,
  OnboardingPreflightResult,
  ReleaseVersionItem,
  RootCauseCardData,
  RunTraceStepItem,
} from './types'

export type {
  AdversarialPlaybookItem,
  DefectLedgerEntry,
  EvalCaseRow,
  EvalSuiteRevisionData,
  HealProposalRecord,
  OnboardingDiscoverResult,
  OnboardingPreflightResult,
  PreflightCheckItem,
  ReleaseVersionItem,
  RootCauseCardData,
  RunTraceStepItem,
} from './types'

export const discoverOnboarding = (body: { target_url: string; api_url?: string; admin_url?: string }) =>
  client.post<unknown, OnboardingDiscoverResult>('/qa-agent/onboarding/discover', body)

export const runOnboardingPreflight = (body: {
  pack_slug?: string
  environment?: string
  urls?: Record<string, string>
  auth_slots?: string[]
  denied_paths?: string[]
}) => client.post<unknown, OnboardingPreflightResult>('/qa-agent/onboarding/preflight', body)

export const listReleaseVersions = (pack_slug?: string) =>
  client.get<unknown, { total: number; items: ReleaseVersionItem[] }>('/qa-agent/versions', {
    params: pack_slug ? { pack_slug } : undefined,
  })

export const createReleaseVersion = (body: { version_code: string; title: string; pack_slug: string }) =>
  client.post<unknown, ReleaseVersionItem>('/qa-agent/versions', body)

export const signoffReleaseVersion = (
  versionId: string,
  body: { status: 'GO' | 'CONDITIONAL_GO' | 'NO_GO'; sign_note: string; waiver?: Record<string, unknown> },
) => client.post<unknown, ReleaseVersionItem>(`/qa-agent/versions/${versionId}/signoff`, body)

export const listOrchestrateSessions = (params?: { pack_slug?: string; version_id?: string }) =>
  client.get<unknown, { total: number; items: Array<Record<string, unknown>> }>('/qa-agent/orchestrate/sessions', {
    params,
  })

export const createOrchestratePlan = (body: {
  pack_slug: string
  instruction: string
  environment: string
  client_targets?: string[]
  version_id?: string
  prod_write_mode?: ProdWriteMode
}) => client.post<unknown, Record<string, unknown>>('/qa-agent/orchestrate/plan', body)

export const executeOrchestrateSession = (sessionId: string, body: { plan_digest: string; human_confirmed: boolean }) =>
  client.post<unknown, Record<string, unknown>>(`/qa-agent/orchestrate/${sessionId}/execute`, body)

export const getOrchestrateTrace = (sessionId: string) =>
  client.get<unknown, { session_id: string; total_steps: number; steps: RunTraceStepItem[] }>(
    `/qa-agent/orchestrate/${sessionId}/trace`,
  )

export const getOrchestrateReproPack = (sessionId: string) =>
  client.get<unknown, Record<string, unknown>>(`/qa-agent/orchestrate/${sessionId}/repro-pack`)

export const getOrchestrateReleaseDecision = (sessionId: string) =>
  client.get<unknown, Record<string, unknown>>(`/qa-agent/orchestrate/${sessionId}/release-decision`)

export const analyzeChangeImpact = (body: {
  pack_slug: string
  changed_files: string[]
  change_summary: string
  environment?: string
}) => client.post<unknown, Record<string, unknown>>('/qa-agent/orchestrate/impact-analysis', body)

export const submitOrchestrateFeedback = (
  sessionId: string,
  body: {
    version_id?: string
    items: Array<{ item_type: 'rule' | 'automation' | 'element'; title: string; payload?: Record<string, unknown> }>
  },
) =>
  client.post<unknown, { applied_count: number; items: Array<Record<string, unknown>> }>(
    `/qa-agent/orchestrate/${sessionId}/feedback`,
    body,
  )

export const listAdversarialPlaybooks = (instruction = '') =>
  client.get<unknown, { total: number; items: AdversarialPlaybookItem[] }>('/qa-agent/playbooks', {
    params: instruction ? { instruction } : undefined,
  })

export const generateEvalRevision = (body: {
  pack_slug: string
  version_code: string
  requirements: string | Array<Record<string, unknown>>
  changed_files?: string[]
  selected_playbooks?: string[]
}) => client.post<unknown, EvalSuiteRevisionData>('/qa-agent/eval-revisions/generate', body)

export const diffEvalRevision = (body: {
  previous_revision: EvalSuiteRevisionData
  new_requirements: string | Array<Record<string, unknown>>
  changed_files?: string[]
  execution_mode?: 'incremental' | 'full'
}) =>
  client.post<unknown, { revision: EvalSuiteRevisionData; execution_scope: Record<string, unknown> }>(
    '/qa-agent/eval-revisions/diff',
    body,
  )

export const runRootCauseDrilldown = (body: {
  case_id: string
  title: string
  failure_reason: string
  http_status?: number
  response_headers?: Record<string, string>
  response_body?: string
}) => client.post<unknown, RootCauseCardData>('/qa-agent/diagnostics/root-cause', body)

export const listDefectLedger = (pack_slug?: string) =>
  client.get<unknown, { total: number; items: DefectLedgerEntry[] }>('/qa-agent/defect-ledger', {
    params: pack_slug ? { pack_slug } : undefined,
  })

export const listHealProposals = (pack_slug?: string) =>
  client.get<unknown, { total: number; items: HealProposalRecord[]; approved_patch_bundle?: Record<string, unknown> }>(
    '/qa-agent/orchestrate/heal-proposals',
    { params: pack_slug ? { pack_slug } : undefined },
  )

export const reviewHealProposal = (proposalId: string, decision: 'APPROVED' | 'REJECTED', note = '') =>
  client.post<unknown, HealProposalRecord>(`/qa-agent/orchestrate/heal-proposals/${proposalId}/review`, {
    decision,
    note,
  })
