import client from '@/api/client'

export type Scope = { pack_slug: string; version_id?: string | null; environment?: string }
export type Scalar = number | string | boolean
export type FieldMap = Record<string, Scalar>
export type Links = Record<string, string>
export type Operation = {
  path: string
  summary?: string
  params?: { name: string; required?: boolean; in?: string }[] | null
  fields?: { path: string; type: string; description?: string; format?: string }[] | null
  auth_required?: boolean
}
export type Source = {
  method?: string
  service?: string
  name: string
  path: string
  channel?: 'web' | 'h5' | 'admin' | 'api'
  bindings?: Links
  fixed_query?: Links
  joins?: Links
  filters?: FieldMap
  selectors?: Links
  rows?: string | null
  collection?: boolean
  event_id?: string | null
  watermark?: string | null
  cursor_param?: string | null
  next_cursor?: string | null
  total?: string | null
  complete?: boolean
  auth_profile?: string | null
}
export const checkKinds = {
  eq: '单值相等', sum: '合计', count: '行数', event_count: '事件次数（含去重核验）',
  unique: '值唯一', all_eq: '每行相等', elapsed_lte: '在时限内完成',
}
export type BusinessCheck = {
  id: string
  label: string
  source: string
  kind: keyof typeof checkKinds
  field?: string | null
  expected?: Scalar | null
  reference?: string | null
  seconds?: number | null
}
export type Definition = {
  rule_key: string
  title: string
  aliases: string[]
  subject_label: string
  subject_prefix?: string
  identity: string
  applies?: FieldMap
  lines?: string | null
  line_key?: string | null
  rationale?: string
  document_ids?: string[]
  sources: Source[]
  checks: BusinessCheck[]
}
export type ReviewAction = 'approve' | 'reject' | 'rollback' | 'revoke'
export type Revision = {
  id: string
  title: string
  rule_key: string
  parent_id?: string | null
  status: 'pending' | 'approved' | 'rejected' | 'revoked' | 'superseded'
  definition: Definition
  author: string
  reviewer?: string
  review_note?: string
  created_at: string
  edge_ids: number[]
  provenance: { origin: string; text?: string; run_id?: string; paths?: string[]; rollback_from?: string
    bridges?: { target: string; path: string; upstream: string; removed: string; key: string }[]
    source_revision?: string; source_version_id?: string; source_version_code?: string }
  changes?: { field: string; before: unknown; after: unknown }[]
  issue?: string
}
export type Observation = {
  id: string
  title: string
  kind: string
  review_status: string
  revision?: string
  count: number
  run_ids: string[]
  last_seen: string
  evidence_digest?: string
  document_id?: string
  endpoint?: string
}
export type Impact = { run_count: number; run_ids: string[]; suite_ids: string[] }
export type BusinessData = Scope & {
  release_status?: string
  roles: string[]
  endpoints: Operation[]
  library?: ContractLibrary
  signals: Observation[]
  documents: { id: string; title: string; detail: string }[]
  revisions: Revision[]
  impacts: Record<string, Impact>
}
export type DraftInput = {
  title: string; aliases: string[]; label: string; prefix: string; root: string
  text: string; document_ids: string[]; use_model: boolean
}
export type PreviewInput = {
  instruction: string
  client_targets?: string[]
  parent_run_id?: string
  attachments?: { filename: string; excerpt: string }[]
}
export type Binding = Pick<Definition, 'title' | 'identity' | 'rule_key' | 'sources' | 'checks' | 'applies' | 'lines' | 'line_key'> & {
  revision?: string
  subject: string
  missing: string[]
  edge_ids: (number | string)[]
  origin?: 'sampled' | 'reviewed' | 'instruction' | 'journey'
  active?: string[]
  support?: number
  reads?: number
  steps?: { id: number; depends_on: number | null; action: string; flow: string }[]
  selection?: string
  write?: boolean
  matched_aliases: string[]
  digest: string
}
export type Preview = {
  matched: boolean
  prompt?: string
  detail?: string
  error?: string
  business_binding?: Binding
  choices?: { key: string; title: string; words: string[]; rationale?: string }[]
}
export type VerdictRow = {
  kind?: string; matched?: number; excluded?: number; event_ids?: Scalar[]; duplicate_deliveries?: number
  evidence?: string; reference_evidence?: string; watermark?: string; exclusion_examples?: FieldMap[]
  id: string; label: string; status: 'PASS' | 'FAIL' | 'BLOCKED'; actual?: unknown
  expected?: unknown; source?: string; field?: string; reason?: string; expected_from?: string
}
export type Evaluated = {
  journey?: { subject: string }
  journeys?: { label: string; subject: string; path: string[]; status: string; book?: string[]; business_code?: string }[]
  requests?: number
  rule_key?: string
  checks: VerdictRow[]
  diagnostics?: Record<string, string>
  outcome: VerdictRow['status']
  evidence_digest: string
  revision?: string
  artifact_id?: string
  plan_digest: string
}
export type Recompute = {
  changed: string[]; original_outcome: string; result: Evaluated; use_current: boolean
}
export type LearnedLink = {
  id: string; title: string; identity: string; root: string; lookup: string; foreign: string; param: string; owner: string
  support: number; verified_runs: number; conflicts: number; blocked: number; active: number; disputed?: boolean; suspended?: boolean
  fields: { field: string; reference: string }[]
}
export type ContractLibrary = {
  discovery?: {
    issue?: string
    streams?: number
    corrections?: { label: string; revision: number; suspended: boolean; recovery: boolean; repeat: number; code?: string | null; errors: string[] }[]
    sandbox?: string[]
    scenarios?: string[]
    hints?: number
    faults?: number
    rejected?: number
    reads?: string[]
    candidates?: { name: string; targets: string[]; outcomes: string[] }[]
    learned?: { label: string; patterns: string[]; confirmed: boolean }[]
    machines?: { name: string; states: string[]; support: number; confirmed: boolean; conflict: boolean }[]
  } | null
  flow_candidates?: { service: string; listing: string; method: string; action: string; kind: string; parameters: string[]; state: string
    match?: { root: string; detail: string; source_key: string; listing_key: string } | null; ambiguous: boolean }[]
  journeys?: { label: string; issue?: string; services?: string[]; catalog?: string; listing?: string
    last_code?: string; discovered?: boolean; query_only?: boolean; transitions?: number; confirmed?: boolean; neighbors?: string[]; listing_key?: string; drift?: boolean
    support?: number; ownership?: boolean; witnesses?: string[]; active?: string[]; candidates?: string[]; conflicts?: string[] }[]
  references?: { service: string; method: string; path: string; source: 'observed' | 'client' }[]
  primary?: string; generation?: number; eligible?: string[]; links: LearnedLink[]
  services: { name: string; digest: string; methods: Record<string, number>; operations: number; fields: number; inputs: number; quarantine: number }[]
  errors?: { path: string; rows: string; reason: string }[]; requests?: number
}
export type IndexedOperation = Operation & {
  candidate_inputs?: { parameter: string; meaning: string; ambiguous: boolean; count: number
    examples: { service: string; path: string; field: string }[] }[]
  method: string; quarantined?: boolean; request_fields: Operation['fields']
}
const base = '/qa-agent/business/'
export const importLibrary = (body: Scope & { files: Record<string, string>; primary: string }) =>
  client.post<unknown, ContractLibrary>(base + 'library', body, { timeout: 180000 })
export const sampleLibrary = (body: Scope & { paths: string[]; generation: number; extend: boolean }) =>
  client.post<unknown, ContractLibrary>(base + 'library/sample', body, { timeout: 180000 })
export const browseLibrary = (params: Scope & { service: string; query: string; offset: number }) =>
  client.get<unknown, { total: number; items: IndexedOperation[] }>(base + 'library', { params })
export const businessWorkspace = (params: Scope) =>
  client.get<unknown, BusinessData>(base + 'workspace', { params })
export const suggestBusiness = (body: Scope & DraftInput) =>
  client.post<unknown, { draft: Definition; notes: string[]; mode: string }>(base + 'suggest', body, { timeout: 360000 })
export const submitBusiness = (body: Scope & { definition: Definition; parent_id?: string | null; signal_id?: string }) =>
  client.post<unknown, Revision>(base + 'proposals', body)
export const amendBusiness = (body: Scope & { revision_id: string; text: string; run_id?: string; check_id?: string }) =>
  client.post<unknown, Revision>(base + 'correct', body)
export const reviewBusiness = (id: string, body: Scope & { action: ReviewAction; note: string }) =>
  client.post<unknown, Revision>(base + 'revisions/' + encodeURIComponent(id) + '/review', body)
export const inheritBusiness = (id: string, body: Scope) =>
  client.post<unknown, Revision>(base + 'revisions/' + encodeURIComponent(id) + '/inherit', body)
export const dismissObservation = (id: string, body: Scope) =>
  client.post<unknown, { status: string }>(base + 'signals/' + encodeURIComponent(id) + '/dismiss', body)
export const previewBusiness = (body: Scope & PreviewInput) =>
  client.post<unknown, Preview>(base + 'preview', body)
export const recompute = (id: string, use_current: boolean) =>
  client.post<unknown, Recompute>('/qa-agent/v2/runs/' + encodeURIComponent(id) + '/recompute', null, { params: { use_current } })

export type Simulation = {
  total: number
  baseline: string
  flipped: number
  historical_flipped: number
  unavailable: number
  items: { run_id: string; original_revision?: string; original?: string; before?: string; after?: string; reason?: string
    changes?: { check_id: string; before?: string; after?: string; actual?: unknown; expected?: unknown }[]
  }[]
}
export const simulateCandidate = (id: string, scope: Scope) =>
  client.post<unknown, Simulation>(base + 'revisions/' + encodeURIComponent(id) + '/simulate', scope, { timeout: 90000 })
export const reviewChangedFinding = (id: string, body: Scope & { run_id: string; note: string }) =>
  client.post<unknown, { status: string }>(base + 'findings/' + encodeURIComponent(id) + '/accept-change', body)
