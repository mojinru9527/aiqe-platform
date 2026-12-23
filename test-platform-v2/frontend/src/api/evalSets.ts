import client from './client'

export interface EvalItemRecord {
  id: number
  eval_set_id: number
  item_code: string
  dimension: string
  dimension_label: string
  priority: 'P0' | 'P1' | 'P2' | string
  is_hard_gate: boolean
  title: string
  source_trace: Record<string, unknown>
  preconditions: string
  target_clients: string[]
  execution_mode: string
  executable_spec: Record<string, unknown>
  oracle: { expected?: string; checks?: string[] }
  review_action: string
  review_note: string
  latest_run_id?: string | null
  execution_outcome: string
  execution_summary: {
    note?: string
    history?: Array<{ client?: string; user_id?: number; recorded_at?: string; outcome: string; note?: string }>
    records?: Array<{
      client: string; run_id?: string; outcome?: string; reason?: string; gap?: string
      diagnosis?: { category: string; reason: string; draft?: { title: string; steps: string[] } }
      business_outcome?: string; session_outcome?: string
      proof?: string
      review_history?: Array<{ reviewer: number; decision: string; recorded_at: string; note: string; evidence_sha256: string }>
      device?: {
        source?: string | string[]
        draft?: string | string[]
        incoming?: string | string[]
        translations?: string[]
        preview?: string
        previews?: string[]
        auto_preview?: string
        context_control?: { source?: string; incoming?: string }
        observations?: Record<string, unknown>
        semantic_assessment?: { verdict: "MATCH" | "FAIL" | "REVIEW"; reasons: string[] }
        language_review?: { approved: boolean }
        translation?: { source?: string; draft?: string; received?: string[]; restored?: string[]
          turns?: Array<{ source: string; draft: string; incoming: string; preview: string; target: string; received: string[] }>
          language: string; member: boolean; targets: string[]; incoming: string; preview: string; delivered?: number; reloaded?: number }
        attempted?: number; retained?: number; warning?: boolean
        requests?: Array<{ path: string; status?: number; query_sport: string; node: string; sha256?: string; observed_ms?: number }>
        screenshots?: Record<string, string>; pending_hosts?: string[]
        model?: string; width?: number; pending_images?: number; match_links?: number
        errors?: string[]; cancelled?: number; reference_error?: string
        resources?: Array<{ type?: string; url?: string; status?: number; reason?: string }>
        news?: Array<{
          phase: 'initial' | 'switched' | 'returned'; status: string; ids: string[]; expected_ids: string[]
          mixed: string[]; placeholders: string[]; shared_placeholders?: string[]; title_mismatches?: string[]; aggregate_match: boolean
        }>
      }
      assertions?: Array<{ phase?: string; check: string; expected: unknown; actual: unknown; status: string }>
    }>
  }
}

export interface EvalWaiverRecord {
  id: number
  eval_set_id: number
  eval_item_id: number
  waiver_type: 'risk_waive' | 'update_spec' | string
  priority_at_waive: string
  business_reason: string
  approver_name: string
  expires_at?: string | null
  status: string
}

export interface KnowledgePatchRecord {
  id: number
  eval_set_id?: number | null
  target_version: string
  trigger_source: string
  operation: string
  target_source_id?: number | null
  card_type: string
  proposed_title: string
  proposed_content: string
  reason: string
  status: string
}

export interface EvalSetDetail {
  id: number
  project_id: number
  pack_slug: string
  target_version: string
  title: string
  scope_profile: 'lite' | 'standard' | 'full' | string
  status: string
  eval_set_hash: string
  quality_score: number
  source_refs?: {
    source_clauses?: string[]
    care?: { smoke: boolean; capability_gaps?: string[]
      readiness?: Record<string, { category?: string; requires: string }>
      defect_links?: Record<string, Record<string, string>>
      regression_focus?: Record<string, string>
      scope?: { v52?: boolean; v5?: boolean; activity?: 'none' | 'forms' | 'translation' | 'journey'; extended: boolean; resume?: boolean; exchange: boolean; member_write: boolean; mobile: boolean }; rules: { id: string; topic: string; rule: string; boundary: string }[] }
    generation?: string
    required_stages?: string[]
    strategy?: {
      git: { state: string; base?: string; head?: string; files?: unknown[] }
      api: { state: string; changes?: unknown[]; before?: string; after?: string }
      scanned: number
      history: { id: number }[]
      topics: string[]
      order: string[]
      skipped: { ref: string; reason: string }[]
      risks: {
        item_code: string; source: string; reason: string; refs: string[]; supports: string[]
        priority: string; clients: string[]; expected: string
      }[]
    }
  }
  quality_breakdown: {
    automatic_coverage?: number
    requirement_coverage?: number
    manual_count?: number
    blocked_dependencies?: number
    total_score?: number
    passed_threshold?: boolean
    missing_ac_ids?: string[]
    deductions?: string[]
    dimensions?: Record<string, { score: number; max: number }>
  }
  ambiguities: string[]
  exclusions: Array<{ dimension?: string; label?: string; reason?: string }>
  release_score?: number | null
  release_verdict: string
  release_breakdown: {
    coverage?: {
      gaps?: Record<string, number>
      p0?: { required: number; verified: number; failed_items: number }
      required: number; observed: number; verified: number; automatic_verified?: number; human_verified?: number
      target_percent: number | null; evidence_percent: number | null
      tested_pass_percent: number | null; unresolved: number
    }
    dimensions?: Record<string, { score: number | null; max: number }>
    release_score?: number
    release_verdict?: string
    baseline_error?: string
    hard_gate_failures?: string[]
    waived_items?: string[]
    counts?: Record<string, number>
  }
  items: EvalItemRecord[]
  waivers: EvalWaiverRecord[]
  knowledge_patches: KnowledgePatchRecord[]
}

export interface EvalSetSummary {
  id: number
  pack_slug: string
  target_version: string
  title: string
  scope_profile: string
  status: string
  quality_score: number
  release_score?: number | null
  release_verdict: string
  created_at?: string | null
}

export function generateEvalSet(payload: {
  pack_slug: string
  title?: string
  git_base?: string
  git_head?: string
  openapi_before?: Record<string, unknown>
  openapi_after?: Record<string, unknown>
  requirement_text: string
  target_version?: string
  scope_profile?: 'lite' | 'standard' | 'full' | 'mobile_h5'
  target_clients?: string[]
  use_ai?: boolean
}): Promise<EvalSetDetail> {
  return client.post('/eval-sets/generate', payload)
}

export function listEvalSets(limit = 20): Promise<EvalSetSummary[]> {
  return client.get('/eval-sets', { params: { limit } })
}

export function getEvalSetDetail(id: number): Promise<EvalSetDetail> {
  return client.get(`/eval-sets/${id}`)
}

export function updateEvalItem(
  evalSetId: number,
  itemId: number,
  payload: {
    title?: string
    priority?: 'P0' | 'P1' | 'P2'
    execution_mode?: 'manual_only'
    review_action?: 'keep' | 'edited' | 'deleted'
    review_note?: string
    propose_kb_patch?: boolean
  },
): Promise<EvalSetDetail> {
  return client.patch(`/eval-sets/${evalSetId}/items/${itemId}`, payload)
}

export function createRetest(setId: number): Promise<EvalSetDetail> {
  return client.post('/eval-sets/' + setId + '/retest')
}

export function approveAndDispatchEvalSet(
  evalSetId: number,
  payload?: { async_mode?: boolean; client_override?: string; client_targets?: string[]; dry_run_dispatch?: boolean },
): Promise<EvalSetDetail> {
  return client.post(`/eval-sets/${evalSetId}/approve-and-dispatch`, payload ?? {})
}

export function addEvalItem(
  evalSetId: number,
  payload: {
    dimension: string
    title: string
    priority?: 'P0' | 'P1' | 'P2'
    preconditions?: string
    target_clients?: string[]
    execution_mode?: 'manual_only' | 'react_agent'
    oracle_expected: string
    oracle_checks?: string[]
    propose_kb_patch?: boolean
  },
): Promise<EvalSetDetail> {
  return client.post(`/eval-sets/${evalSetId}/items`, payload)
}

export function syncEvalSetRuns(evalSetId: number): Promise<EvalSetDetail> {
  return client.post(`/eval-sets/${evalSetId}/sync-runs`)
}

export type LanguageDecision = 'approve' | 'reject' | 'revoke'

export function reviewLanguage(setId: number, itemId: number, payload: {
  client: string; proof: string; decision: LanguageDecision; note: string
}): Promise<EvalSetDetail> {
  return client.post('/eval-sets/' + setId + '/items/' + itemId + '/language-review', payload)
}

export function waiveEvalItem(
  evalSetId: number,
  itemId: number,
  payload: {
    waiver_type: 'risk_waive' | 'update_spec'
    business_reason: string
    approver_name?: string
    ttl_days?: number
    auto_create_defect?: boolean
    updated_oracle_text?: string
  },
): Promise<EvalSetDetail> {
  return client.post(`/eval-sets/${evalSetId}/items/${itemId}/waive`, payload)
}

export type ManualOutcome = 'PASS' | 'FAIL' | 'BLOCKED'

export function recordManualOutcome(
  setId: number, itemId: number, outcome: ManualOutcome, note: string, channel?: string,
  proof?: { build: string; role: string; environment: string; evidence_png: string },
): Promise<EvalSetDetail> {
  return client.post(`/eval-sets/${setId}/items/${itemId}/outcome`, { outcome, summary: { note, ...proof, ...(channel && { client: channel }) } })
}

export function listKnowledgePatches(
  status: string, signal: AbortSignal, beforeId?: number,
): Promise<KnowledgePatchRecord[]> {
  return client.get('/knowledge/patches', { params: { status, limit: 51, before_id: beforeId }, signal })
}

export function applyKnowledgePatch(
  patchId: number,
  decision: 'apply' | 'reject' = 'apply',
): Promise<{ patch: KnowledgePatchRecord; kb_result: unknown; retest_eval_set_id?: number | null }> {
  return client.post(`/knowledge/patches/${patchId}/apply`, { decision })
}


export function getEvalScreenshot(setId: number, digest: string): Promise<Blob> {
  return client.get('/eval-sets/' + setId + '/screenshots/' + digest, { responseType: 'blob' })
}
