import type { ClarificationQuestionItem, EvalCaseExecutionRecord, EvalRoundSummary, RequirementPointItem } from './typesProof'
export type * from './typesProof'

export interface OnboardingDiscoverResult {
  target_url: string
  origin: string
  discovery_mode?: 'static_html' | 'playwright_spa'
  reachable: boolean
  http_status: number
  latency_ms: number
  title: string
  fetch_error: string
  discovered_routes: Array<{ url: string; path: string }>
  discovered_controls: Array<{ tag: string; type: string; identifier: string; selector: string; aria_label: string }>
  discovered_xhr_endpoints: string[]
  suggested_allowed_origins: string[]
  suggested_denied_paths: string[]
}

export interface PreflightCheckItem {
  key: string
  title: string
  ok: boolean
  severity: 'BLOCKER' | 'WARN' | 'INFO'
  details: unknown
}

export interface OnboardingPreflightResult {
  pack_slug: string
  environment: string
  status: 'READY' | 'DEGRADED' | 'BLOCKED'
  ok: boolean
  checks: PreflightCheckItem[]
}

export interface ReleaseVersionItem {
  id: string
  project_id: number
  version_code: string
  title: string
  pack_slug: string
  status: 'TESTING' | 'GO' | 'CONDITIONAL_GO' | 'NO_GO'
  signed_by: string | null
  signed_at: string | null
  sign_note: string
  waiver: Record<string, unknown>
  fed_back_count: number
  created_at: string | null
  updated_at: string | null
}

export interface RunTraceStepItem {
  id: string
  step_index: number
  step_id: string
  status: 'PASS' | 'FAIL' | 'BLOCKED' | 'SKIPPED'
  thought: string
  action: Record<string, unknown>
  observation: Record<string, unknown>
  assertions: Array<Record<string, unknown>>
  screenshot_path: string
  duration_ms: number
  created_at: string | null
}

export interface AdversarialPlaybookItem {
  playbook: {
    playbook_id: string
    title: string
    category: string
    severity: 'P0' | 'P1' | 'P2'
    description: string
    default_enabled: boolean
    requires_canary_only_in_prod: boolean
    checks: Array<{ check_id: string; title: string; severity: string; oracle: Record<string, unknown> }>
  }
  matched_score: number
  matched_reasons: string[]
  recommended: boolean
}

export interface EvalCaseRow {
  case_id: string
  dimension: string
  priority: 'P0' | 'P1' | 'P2'
  title: string
  preconditions: string
  steps: string[]
  oracle: Record<string, unknown>
  playbook_id: string
  requirement_ref: string
  status: string
  diff_status: 'UNCHANGED' | 'MODIFIED' | 'ADDED' | 'DEPRECATED'
  previous_oracle: Record<string, unknown> | null
  evidence_source?: 'AUTO' | 'MANUAL' | 'NONE'
  evidence_note?: string
  screenshot_ref?: string
  root_cause_card?: Record<string, unknown> | null
  execution_history?: EvalCaseExecutionRecord[]
  blocks_release: boolean
}

export interface EvalSuiteRevisionData {
  revision_id?: string
  pack_slug: string
  version_code: string
  revision: number
  title: string
  requirement_points?: RequirementPointItem[]
  selected_playbooks: string[]
  cases: EvalCaseRow[]
  coverage: { total_points: number; covered_points: number; coverage_rate: number; uncovered_point_ids: string[] }
  diff_summary: Record<string, number>
  review_status?: 'DRAFT' | 'REVIEWED_FROZEN'
  reviewed_by?: string
  reviewed_at?: string | null
  review_note?: string
  clarification_questions?: ClarificationQuestionItem[]
  pack_rules_applied?: string[]
  source_doc_summary?: Record<string, unknown>
  rounds_summary?: EvalRoundSummary[]
  generation_mode?: string
  model_used?: string
  degraded_reason?: string
  revision_proof: string
}

export interface RootCauseCardData {
  case_id: string
  title: string
  severity: 'P0' | 'P1' | 'P2'
  phenomenon: string
  root_cause_category: string
  root_cause_summary: string
  fix_suggestion: string
  confidence: number
  diagnostic_steps: Array<{ step_no: number; kind: string; summary: string; evidence: Record<string, unknown> }>
  redacted_evidence_refs: string[]
  card_proof: string
}

export interface DefectLedgerEntry {
  business_retest?: {
    rule_key: string; subject: string; check_id: string; revision: string; run_id: string
    verified_run?: string; changed_rule_run?: string; change_reviewer?: string; change_note?: string
  } | null
  fingerprint: string
  severity: string
  status: string
  title: string
  root_cause: string
  fix_suggestion: string
  first_version_id: string | null
  last_version_id: string | null
}

export interface HealProposalRecord {
  proposal_id: string
  pack_slug: string
  session_id: string
  status: 'PENDING_REVIEW' | 'APPROVED' | 'REJECTED'
  page_ref: string
  control_ref: string
  old_selector: string
  new_selector: string
  confidence: number
  reviewer: string
  review_note: string
}

export interface KnowledgeFeedbackEntry {
  id: string
  version_id: string | null
  session_id: string
  pack_slug: string
  item_type: 'rule' | 'automation' | 'element'
  title: string
  payload: Record<string, unknown>
  applied_by: string
  applied_at: string | null
}

export interface FeedbackCandidateItem {
  candidate_id: string
  item_type: 'rule' | 'automation' | 'element'
  title: string
  detail: string
  payload: Record<string, unknown>
}

export interface AutomationPrefsData {
  pack_slug: string
  required_suite_ids: string[]
  alert_channel: 'webhook' | 'feishu' | 'dingtalk' | 'slack'
  alert_webhook: string
  notify_on_fail_only: boolean
}

export interface SandboxProbeResultData {
  run_id: string
  session_id?: string
  outcome: 'PASS' | 'FAIL' | 'BLOCKED' | 'TIMEOUT'
  duration_ms: number
  stdout: string
  stderr: string
  blocked_reason: string
  trace_steps: RunTraceStepItem[]
}
