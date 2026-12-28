import type { EvalCaseRow, EvalSuiteRevisionData, ReleaseVersionItem, RootCauseCardData } from './types'

export interface RequirementPointItem {
  point_id: string
  text: string
  priority: 'P0' | 'P1' | 'P2'
  dev_status?: 'READY' | 'IN_DEVELOPMENT' | 'BLOCKED'
  targets?: string[]
  expected_oracle?: Record<string, unknown>
}

export interface ClarificationQuestionItem {
  question_id: string
  category: string
  severity: 'BLOCKER' | 'WARN'
  question: string
  why_it_matters: string
  status: 'OPEN' | 'CLARIFIED'
  answer: string
}

export interface EvalCaseExecutionRecord {
  round_no: number
  executed_at: string
  status: string
  evidence_source: 'AUTO' | 'MANUAL' | 'NONE'
  duration_ms?: number
  http_status?: number
  target_url?: string
  observation?: string
  reviewer?: string
  screenshot_ref?: string
  session_id?: string
}

export interface EvalRoundSummary {
  round_no: number
  executed_at: string
  mode: string
  environment: string
  target_url: string
  session_id: string
  total_active: number
  executed_count: number
  reused_pass_count?: number
  passed: number
  failed: number
  needs_verify?: number
  pending_backend: number
  blocked: number
  not_run: number
  pass_rate: number
}

export interface ImportedDocResult {
  source_type: 'openapi' | 'prd_markdown' | 'mixed'
  documents: Array<{ filename: string; digest: string; source_type: string; rules: number; endpoints: number }>
  filename: string
  endpoints: Array<{ method: string; path: string; summary: string; redline: boolean }>
  rules: Array<{ id: string; title: string; detail: string; redline: boolean; kind?: string; source_name?: string; source_digest?: string }>
  requirement_points: RequirementPointItem[]
  redline_count: number
  suggested_denied_paths: string[]
}

export interface ReadinessBlockingGate {
  code: string
  severity: 'BLOCKER' | 'WAIVABLE'
  message: string
}

export interface VersionReadinessData {
  version_id: string
  version_code: string
  pack_slug: string
  version_status: string
  requirements: {
    total: number
    covered: number
    coverage_rate: number
    ready_count: number
    in_dev_count: number
    blocked_count: number
  }
  review: {
    has_revision: boolean
    revision_id: string
    revision_no: number
    review_status: 'DRAFT' | 'REVIEWED_FROZEN'
    reviewed_by: string
    reviewed_at: string | null
    review_note: string
  }
  execution: {
    total_active: number
    executed_count: number
    auto_count: number
    manual_count: number
    pass_count: number
    manual_pass_count: number
    fail_count: number
    manual_fail_count: number
    needs_verify_count?: number
    pending_backend_count: number
    blocked_count: number
    not_run_count: number
    stale_count: number
    pass_rate: number
    p0_total: number
    p0_passed: number
    p0_completion_rate: number
    trace_steps_count: number
    rounds_summary: EvalRoundSummary[]
  }
  defects: {
    open_p0: number
    open_p1: number
    open_p2: number
    total_open: number
    fixed_count: number
  }
  canary: { residue_detected: boolean }
  stages: Array<{ key: string; label: string; status: 'DONE' | 'IN_PROGRESS' | 'BLOCKED' | 'PENDING' }>
  blocking_gates: ReadinessBlockingGate[]
  can_go: boolean
  can_conditional_go: boolean
  recommended_verdict: 'GO' | 'CONDITIONAL_GO' | 'NO_GO'
}

export interface EvalExecuteResultData {
  revision: EvalSuiteRevisionData
  session_id: string
  round_summary: EvalRoundSummary
  trace_count: number
}

export interface AcceptanceReportData {
  version: ReleaseVersionItem
  readiness: VersionReadinessData
  cases_matrix: EvalCaseRow[]
  defects: Array<{
    id: string
    fingerprint: string
    severity: string
    status: string
    title: string
    root_cause: string
    fix_suggestion: string
  }>
  knowledge_feedback: Array<{
    id: string
    item_type: string
    title: string
    applied_by: string
  }>
  generated_at: string
  report_digest: string
  markdown: string
}

export type EvalCaseRootCause = RootCauseCardData | Record<string, unknown> | null
