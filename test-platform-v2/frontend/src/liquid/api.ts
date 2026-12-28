import client from '@/api/client'
import type { ProdWriteMode } from './store'
import type {
  AdversarialPlaybookItem,
  AutomationPrefsData,
  DefectLedgerEntry,
  EvalCaseRow,
  EvalSuiteRevisionData,
  FeedbackCandidateItem,
  HealProposalRecord,
  KnowledgeFeedbackEntry,
  OnboardingDiscoverResult,
  OnboardingPreflightResult,
  ReleaseVersionItem,
  RootCauseCardData,
  RunTraceStepItem,
  SandboxProbeResultData,
} from './types'

export type {
  AdversarialPlaybookItem,
  AutomationPrefsData,
  DefectLedgerEntry,
  EvalCaseRow,
  EvalSuiteRevisionData,
  FeedbackCandidateItem,
  HealProposalRecord,
  KnowledgeFeedbackEntry,
  OnboardingDiscoverResult,
  OnboardingPreflightResult,
  PreflightCheckItem,
  ReleaseVersionItem,
  RootCauseCardData,
  RunTraceStepItem,
  SandboxProbeResultData,
} from './types'

export * from './apiProof'
export type * from './typesProof'

export const discoverOnboarding = (body: {
  target_url: string
  api_url?: string
  admin_url?: string
  use_browser?: boolean
  allow_private?: boolean
}) => client.post<unknown, OnboardingDiscoverResult>('/qa-agent/onboarding/discover', body)

export const saveOnboardingRules = (body: {
  pack_slug: string
  rules: Array<{ title: string; detail?: string; payload?: Record<string, unknown> } | string>
}) => client.post<unknown, { applied_count: number; items: KnowledgeFeedbackEntry[] }>('/qa-agent/onboarding/rules', body)

export const listKnowledgeFeedback = (params?: {
  pack_slug?: string
  version_id?: string
  item_type?: 'rule' | 'automation' | 'element'
}) =>
  client.get<unknown, { total: number; items: KnowledgeFeedbackEntry[] }>('/qa-agent/knowledge-feedback', { params })

export const runOnboardingPreflight = (body: {
  pack_slug?: string
  environment?: string
  urls?: Record<string, string>
  auth_slots?: string[]
  api_probe_path?: string
  allow_private?: boolean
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

export const cancelOrchestrateSession = (sessionId: string, reason = '用户手动终止执行') =>
  client.post<unknown, Record<string, unknown>>(`/qa-agent/orchestrate/${sessionId}/cancel`, { reason })

export const runSandboxProbe = (sessionId: string, body: { code: string; timeout_seconds?: number }) =>
  client.post<unknown, SandboxProbeResultData>(`/qa-agent/orchestrate/${sessionId}/sandbox-probe`, body)

export const getFeedbackCandidates = (sessionId: string) =>
  client.get<unknown, { session_id: string; pack_slug: string; total: number; items: FeedbackCandidateItem[] }>(
    `/qa-agent/orchestrate/${sessionId}/feedback-candidates`,
  )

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
  version_id?: string
  requirements: string | Array<Record<string, unknown>>
  changed_files?: string[]
  selected_playbooks?: string[]
  source_doc_summary?: Record<string, unknown>
}) => client.post<unknown, EvalSuiteRevisionData>('/qa-agent/eval-revisions/generate', body)

export const diffEvalRevision = (body: {
  previous_revision: EvalSuiteRevisionData
  new_requirements: string | Array<Record<string, unknown>>
  changed_files?: string[]
  execution_mode?: 'incremental' | 'full'
  source_doc_summary?: Record<string, unknown>
  version_id?: string
}) =>
  client.post<unknown, { revision: EvalSuiteRevisionData; execution_scope: Record<string, unknown> }>(
    '/qa-agent/eval-revisions/diff',
    body,
  )

export const getLatestEvalRevision = (pack_slug: string, version_code?: string) =>
  client.get<unknown, EvalSuiteRevisionData | null>('/qa-agent/eval-revisions/latest', {
    params: { pack_slug, ...(version_code ? { version_code } : {}) },
  })

export const updateEvalRevision = (revisionId: string, body: { title?: string; cases?: EvalCaseRow[] }) =>
  client.put<unknown, EvalSuiteRevisionData>(`/qa-agent/eval-revisions/${revisionId}`, body)

export const getAutomationPrefs = (packSlug: string) =>
  client.get<unknown, AutomationPrefsData>(`/qa-agent/packs/${packSlug}/automation-prefs`)

export const saveAutomationPrefs = (packSlug: string, body: Omit<AutomationPrefsData, 'pack_slug'>) =>
  client.put<unknown, AutomationPrefsData>(`/qa-agent/packs/${packSlug}/automation-prefs`, body)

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
