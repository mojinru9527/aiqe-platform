import type { LoginOut } from '@/api/apiContract'
/**
 * 业务类型（P0 手写）。
 * 后续可用 `npm run gen:api` 从后端 OpenAPI 自动生成 src/types/api.d.ts 替代。
 */
export interface User {
  id: number
  username: string
  nickname: string
  email: string
}

export interface Project {
  id: number
  code: string
  name: string
  description?: string
  status?: number
  owner_id?: number
}

export type LoginResult = LoginOut

export interface MeResult {
  user: User
  projects: Project[]
  permissions: string[]
  current_project_id: number | null
}

export interface MenuItem {
  code: string
  name: string
  path: string
  icon: string
  sort: number
  children?: MenuItem[]
}

export interface PublicAccessConfig {
  registration_enabled: boolean
  invite_code_required: boolean
  modules: MenuItem[]
}

// ========== P4: Dashboard / Report / Schedule ==========

export interface CaseTypeStat {
  case_type: string
  label: string
  color: string
  count: number
  execution_total: number
  execution_pass: number
  execution_fail: number
  pass_rate: number
  fail_rate: number
}

export interface CaseTypePriority {
  case_type: string
  label: string
  color: string
  p0: number
  p1: number
  p2: number
  p3: number
  total: number
}

export interface DashboardStats {
  total_cases: number
  total_plans: number
  api_cases: number
  pass_rate: number
  case_type_stats: CaseTypeStat[]
  priority_distribution: CaseTypePriority[]
  time_range: { start: string | null; end: string | null } | null
}

export interface DashboardTodo {
  reviews: TodoBucket
  running: TodoBucket
  failures: TodoBucket
  releases: TodoBucket
}

export interface TodoBucket {
  count: number
  items: TodoItem[]
}

export interface TodoItem {
  id: string
  title: string
  subtitle: string
  link: string
}


// ========== 需求文档 ==========

export interface RequirementDocumentBrief {
  id: number
  project_id: number
  creator_id: number
  creator_name: string
  title: string
  file_type: string
  source_ref: string
  source_url?: string
  status: string
  extraction_status?: string  // not_started | extracting | pending_review | confirmed
  extraction_meta?: string
  extraction_progress?: number  // V2: 0.0 - 1.0
  imported_count: number
  imported_func_count: number
  imported_api_count: number
  diff_json?: string       // batch-26: version diff data (JSON string)
  diff_status?: string     // batch-26: "initial" | "update"
  version?: string         // batch-26: parsed version
  parsed_type: string
  created_at: string | null
}

export interface RequirementDocument extends RequirementDocumentBrief {
  content: string
  excel_cases: Record<string, string>[]
  linked_swagger_id?: number | null
  linked_api_endpoint_ids?: number[]
}

export interface RequirementCoverage {
  document_id: number
  title: string
  status: string
  total_cases: number
  imported_count: number
  cases_in_plans: number
  cases_executed: number
  cases_passed: number
  cases_with_defects: number
  coverage_rate: number
  execution_rate: number
  pass_rate: number
  cases: Record<string, unknown>[]
}

export interface AIGeneratedCase {
  index: number
  title: string
  case_type: string     // "manual"
  priority: string      // "P0" | "P1" | "P2" | "P3"
  domain: string
  module: string
  preconditions: string
  steps: string          // JSON string
  expected_result: string
  api_method: string
  api_endpoint: string
  remark: string
  imported: boolean      // whether this case has been imported
  client_scope?: string[]  // ["app", "pc", "web"] — applicable client platforms
}

// Requirement Analysis (two-phase AI output)
export interface Issue {
  severity: string       // "high" | "medium" | "low"
  description: string
  suggestion: string
}

export interface ExtractedRequirement {
  id: string             // "REQ-1"
  title: string
  description: string
  type: string           // "functional" | "ui" | "data" | "integration"
  issues: Issue[]
}

export interface RequirementAnalysis {
  extracted_requirements: ExtractedRequirement[]
  overall_assessment: string
}

export interface CoverageReportItem {
  module: string
  function_point: string
  covered: boolean
  case_count: number
}

export interface CoverageGap {
  module: string
  function_point: string
}

export interface CoverageReport {
  matrix: CoverageReportItem[]
  gaps: CoverageGap[]
  gap_count: number
  total_fp: number
  covered_fp: number
  coverage_rate: number
}

export interface ReleaseBundleBrief {
  id: number
  name: string
  client_version: string
  status: string
}

export interface ProductionDiffItem {
  name: string
  change_type: 'new' | 'matched' | 'missing'
  matched_with?: string
  source?: string
}

export interface ProductionDiffResult {
  summary: {
    production_total: number
    requirement_total: number
    new_count: number
    matched_count: number
    missing_count: number
  }
  items: ProductionDiffItem[]
  warnings: string[]
}

export interface AIGenerateResult {
  document_id: number
  requirement_analysis?: RequirementAnalysis | null
  functional_cases: AIGeneratedCase[]
  api_cases?: AIGeneratedCase[]
  raw_response: string
  extraction_summary?: string      // Lanhu extraction status info
  coverage_report?: CoverageReport | null   // C116-3/C117-1 覆盖缺口报告
}

// ── API endpoint matching (batch-34) ──

export interface ApiMatchItem {
  req_id: string
  title?: string
  endpoint_id: number
  method: string
  path: string
  summary: string
  confidence: number
}

export interface ApiMatchSelection {
  service_id: number | null
  endpoint_ids: number[]
}

// ── Stage 1: Feature Extraction ──

export interface TestFunctionPoint {
  id: string              // "FP-1"
  title: string
  description: string
  type: string            // "functional" | "ui" | "data" | "integration"
  client_scope: string[]  // ["app", "pc", "web"] — applicable client platforms
  issues: Issue[]
}

export interface VersionInfo {
  version: string
  title: string
  update_items: string[]
  clients: string[]
  folder_hint: string
}

export interface TestModule {
  id: string              // "MOD-1"
  name: string
  description: string
  function_points: TestFunctionPoint[]
}

export interface FeatureExtractionResult {
  document_id: number
  modules: TestModule[]
  overall_assessment: string
  raw_response: string
  extraction_summary?: string
  extraction_status?: string       // not_started | extracting | pending_review | confirmed
  version_info?: VersionInfo[]     // parsed version info from changelog
  client_summary?: string          // e.g. "涉及 App端、PC端"
  // V2 enhanced extraction
  truncated?: boolean              // True if extraction was cut off
  extraction_progress?: number     // 0.0-1.0
  versions_total?: number          // Total versions from changelog
  versions_done?: number           // Versions fully extracted
  diff_summary?: Record<string, unknown>
  inherited_from_version?: string
  extraction_meta?: string
}

export interface ExtractionConfirmRequest {
  action: 'confirm' | 'reject'
  modules?: TestModule[]
  rejected_modules?: string[]
  rejected_notes?: string
}

export interface ReportItem {
  id: number
  report_id: string
  name: string
  description: string
  plan_id: number
  template_id?: number
  plan_name: string
  creator_id: number
  created_at: string | null
  updated_at: string | null
}

export interface ScheduleItem {
  id: number
  name: string
  description: string
  plan_id: number
  plan_name: string
  cron_expression: string
  enabled: boolean
  next_run: string | null
  last_run: string | null
  created_at: string | null
}

export interface ScheduleRunItem {
  id: number
  schedule_id: number
  status: string
  result: Record<string, number> | null
  error_message: string
  started_at: string | null
  finished_at: string | null
}

// ========== P5: Defect / AV / UI ==========

export interface DefectItem {
  id: number
  defect_id: string
  title: string
  description: string
  severity: string
  status: string
  case_id: number | null
  execution_id: number | null
  aiqe_run_id?: string | null
  aiqe_node_run_id?: string | null
  reproduction_steps?: Array<{ action: string; expected: string; evidence_ref?: string }> | null
  evidence_refs?: string[] | null
  ac_refs?: string[] | null
  is_draft?: boolean
  assignee_id: number
  assignee_name: string
  external_id: string
  external_url: string
  creator_id: number
  creator_name: string
  case_title: string
  resolved_at: string | null
  created_at: string | null
  updated_at: string | null
}

export interface AvTaskItem {
  id: number
  task_id: string
  name: string
  stream_url: string
  protocol: string
  status: string
  last_result: string
  creator_id: number
  creator_name: string
  metrics: AvMetricItem[]
  measurements: AvMeasurementItem[]
  created_at: string | null
  updated_at: string | null
}

export interface AvMetricItem {
  id: number
  task_id: number
  metric_name: string
  metric_value: number
  threshold: number
  pass_: boolean
  detail: string
}

export interface AvMeasurementItem {
  id: number
  task_id: number
  metric_type: string
  metric_name: string
  scenario: string
  method: string
  environment: string
  device_info: string
  network_condition: string
  samples: number[]
  sample_count: number
  unit: string
  threshold: number
  comparator: '<=' | '>='
  mean: number
  median: number
  min: number
  max: number
  stddev: number
  p95: number
  pass_basis: 'mean' | 'p95'
  passed: boolean
  simulated: false
  notes: string
  creator_id: number
  created_at: string | null
  updated_at: string | null
}

export interface AvMeasurementTemplate {
  metric_type: string
  name: string
  unit: string
  threshold: number
  comparator: '<=' | '>='
  pass_basis: 'mean' | 'p95'
  method: string
  preconditions: string[]
}

export interface UiJobItem {
  id: number
  name: string
  description: string
  test_spec: string
  browser: string
  environment_id: number | null
  case_id: number | null
  case_title: string
  cron_expression: string
  schedule_enabled: boolean
  status: string
  last_result: Record<string, any> | null
  creator_id: number
  creator_name: string
  last_run_status: string
  last_run_time: string | null
  created_at: string | null
  updated_at: string | null
}

export interface UiRunItem {
  id: number
  job_id: number
  status: string
  result: Record<string, any> | null
  screenshots: string[]
  video_url: string
  trace_id: string
  base_url: string
  browser: string
  duration: number | null
  error_message: string
  stdout: string
  stderr: string
  artifact_dir: string
  report_json_path: string
  html_report_path: string
  process_id: number | null
  cancel_requested: boolean
  started_at: string | null
  finished_at: string | null
}

export interface UiRunArtifact {
  name: string
  path: string
  size_bytes: number
  type: string
}

export interface RunnerHealth {
  npx: boolean
  playwright: boolean
  version: string
  browsers_installed: boolean
  max_concurrent: number
  running: number
}

export interface DefectTransition {
  id: number
  defect_id: number
  from_status: string
  to_status: string
  comment?: string
  operator_id?: number
  operator_name?: string
  created_at: string
}

export interface DefectComment {
  id: number
  defect_id: number
  content: string
  author_id?: number
  author_name?: string
  created_at: string
}

export interface DefectAttachment {
  id: number
  defect_id: number
  filename: string
  file_size: number
  mime_type?: string
  uploader_name?: string
  created_at: string
}

export interface ProjectDetail {
  id: number
  code: string
  name: string
  description: string
  owner_id: number
  config: string
  status: number
  created_at: string | null
  updated_at: string | null
}

// ── Environment & Variables ──

export interface Environment {
  id: number
  project_id: number
  name: string
  env_type: string           // dev | test | staging | prod
  base_url: string
  description: string
  is_production?: boolean
  prod_write_mode?: 'STRICT_READONLY' | 'CONTROLLED_CANARY'
  access_type?: 'public' | 'internal' | string
  execution_mode?: 'on_platform' | 'runner' | string
  runner_key?: string
  created_at: string | null
  updated_at: string | null
}

export interface EnvironmentVariable {
  id: number
  environment_id: number
  key: string
  value: string
  encrypted: boolean
  description: string
  created_at: string | null
  updated_at: string | null
}

// ── TestCase Version ──

export interface TestCaseVersion {
  id: number
  case_id: number
  version_number: number
  changed_by: number
  changed_fields: string[]
  created_at: string | null
}

export interface TestCaseVersionDetail extends TestCaseVersion {
  snapshot: Record<string, any>
}

// ── API Test Execution ──

export interface ApiAssertion {
  type: string           // "status_code" | "jsonpath" | "regex" | "response_time"
  path?: string          // JSONPath or field
  expected: any
  operator: string       // "eq" | "neq" | "gt" | "lt" | "contains" | "exists" | "regex"
  pattern?: string       // for regex type
}

export interface ApiExecutionResult {
  status: string
  status_code: number
  response_headers: Record<string, string>
  response_body: any
  duration_ms: number
  assertions: ApiAssertionResult[]
  all_pass: boolean
  error?: string
  executed_at?: string
}

export interface ApiAssertionResult {
  type: string
  expected: any
  actual: any
  passed: boolean
  message: string
}

export interface QuickExecuteRequest {
  method: string
  url: string
  headers: string       // JSON string
  body: string          // JSON string
  assertions?: string
  environment_id?: number
  dataset_id?: number
  confirm_prod?: boolean
  service_name?: string  // for asset debug: service name for URL composition
  query_params?: string  // JSON string of query key-value pairs
}

// ── Dataset (V2.5) ──

export interface Dataset {
  id: number
  project_id: number
  name: string
  description: string
  source_type: 'csv' | 'json' | 'sql'
  raw_content: string
  sql_query: string
  connection_string: string
  row_count: number
  columns_meta: string     // JSON string: ["col1", "col2", ...]
  created_at: string | null
  updated_at: string | null
}

export interface DatasetListItem {
  id: number
  project_id: number
  name: string
  description: string
  source_type: string
  row_count: number
  columns_meta: string
  created_at: string | null
  updated_at: string | null
}

export interface DatasetPreview {
  columns: string[]
  rows: Record<string, string>[]
  total_rows: number
}

export interface DatasetUploadResponse {
  dataset: Dataset
  preview: DatasetPreview
}

export interface BatchExecutionResult {
  status: string
  batch_mode: boolean
  dataset_id: number
  columns: string[]
  total_rows: number
  passed: number
  failed: number
  per_row: Array<{
    row_index: number
    row_data: Record<string, string>
    result: ApiExecutionResult
  }>
  executed_at: string
}

// ── Cross-Project Dashboard (V2.5) ──

export interface CrossProjectCard {
  project_id: number
  project_name: string
  total_cases: number
  total_plans: number
  api_cases: number
  pass_rate: number
  defect_count: number
}

export interface CrossProjectAggregate {
  total_projects: number
  total_cases: number
  total_plans: number
  total_api_cases: number
  overall_pass_rate: number
  total_defects: number
}

export interface TrendPoint {
  date: string
  pass_rate?: number
  total_execs?: number
  count?: number
}

export interface CrossProjectTrends {
  pass_rate: TrendPoint[]
  defects: TrendPoint[]
}

export interface CrossProjectStats {
  projects: Array<{ id: number; code: string; name: string }>
  aggregate: CrossProjectAggregate
  per_project: CrossProjectCard[]
  trends: CrossProjectTrends
}

// ── TestCase Review ──

export interface TestCaseReviewTransition {
  id: number
  case_id: number
  from_status: string
  from_label: string
  to_status: string
  to_label: string
  comment: string
  reviewer_id: number
  reviewer_name: string
  created_at: string | null
}

// ── Quality Gate ──

export interface QualityGateConfig {
  project_id: number
  pass_rate_threshold: number
  p0_max: number
  p1_max: number
  enabled: boolean
  is_default?: boolean
}

// ── Integration Config (V2.6) ──

export interface IntegrationConfig {
  id: number
  project_id: number
  name: string
  provider_type: 'jira' | 'tapd'
  base_url: string
  auth_json: string       // always "********" in response
  field_mapping: string    // JSON string
  sync_direction: string   // bidirectional | push_only | pull_only
  sync_interval_minutes: number
  enabled: boolean
  created_at: string | null
  updated_at: string | null
}

export interface SyncLog {
  id: number
  integration_id: number
  defect_id: number
  direction: 'push' | 'pull'
  status: 'success' | 'failed' | 'skipped'
  external_id: string
  message: string
  created_at: string | null
}

export interface TestConnectionResult {
  success: boolean
  message: string
}

// ── API Test Asset Types (接口测试模块优化) ──

export interface ApiService {
  id: number
  project_id: number
  name: string
  display_name: string
  description: string
  default_base_path: string
  owner: string
  status: string
  endpoint_count: number
  created_at: string | null
  updated_at: string | null
}

export interface ApiEndpoint {
  id: number
  project_id: number
  service_id: number
  service_name?: string
  module: string
  method: string
  path: string
  summary: string
  description: string
  remark: string
  request_schema: string
  response_schema: string
  auth_required: boolean
  deprecated: boolean
  source: string
  import_batch_id: number | null
  version: string
  created_at: string | null
  updated_at: string | null
}

export interface ApiImportPreview {
  service_name: string
  version: string
  total_count: number
  new_count: number
  existing_count: number
  doc_url: string
  spec_urls: string[]
  discovered_by: string
  modules: Array<{ name: string; count: number }>
  endpoints: Array<{
    module: string
    method: string
    path: string
    summary: string
    source: string
    _exists?: boolean
  }>
  errors: Array<{ method: string; path: string; error: string }>
}

export interface ApiImportResult {
  batch_id: number
  service_name: string
  version: string
  total_count: number
  created_count: number
  updated_count: number
  skipped_count: number
  generated_case_count: number
  errors: Array<{ method: string; path: string; error: string }>
}

export interface ApiExecutionTask {
  id: number
  project_id: number
  task_id: string
  name: string
  environment_id: number | null
  service_id: number | null
  status: string
  total: number
  passed: number
  failed: number
  skipped: number
  trigger_type: string
  creator_id: number
  confirm_prod?: boolean
  started_at: string | null
  finished_at: string | null
  created_at: string | null
}

export interface ApiExecutionTaskItem {
  id: number
  task_id: number
  case_id: number
  status: string
  duration_ms: number
  request_snapshot: string
  response_snapshot: string
  assertion_results: string
  error_message: string
  created_at: string | null
}

export interface ApiTaskDetail extends ApiExecutionTask {
  items: ApiExecutionTaskItem[]
}

export interface GenerateApiCasesRequest {
  endpoint_id?: number
  endpoint_data?: Record<string, any>
  templates?: string[]
  import_to_case_library?: boolean
  module?: string
  service_name?: string
}

export interface BatchGenerateRequest {
  endpoint_ids: number[]
  templates?: string[]
  import_to_case_library?: boolean
}

export interface ApiTaskCreateRequest {
  name: string
  environment_id?: number
  service_id?: number
  case_ids: number[]
  confirm_prod?: boolean
}

// ========== 知识中心 (RAG / Agent 持续学习) ==========

export interface KnowledgePage<T> {
  total: number
  page: number
  page_size: number
  items: T[]
}

export interface KnowledgeSource {
  id: number
  project_id: number
  source_type: string
  source_id: number | null
  title: string
  source_ref: string
  version: string
  status: string
  created_at?: string
  // 详情附加字段
  content_hash?: string
  iteration_id?: number | null
  raw_content?: string
  metadata_json?: string
  updated_at?: string
  // PARA + domain 字段
  para_category?: string
  knowledge_domain?: string
  freshness_score?: number
  last_verified_at?: string | null
  // 知识溯源
  module_name?: string | null
}

export interface KnowledgeChunk {
  id: number
  project_id: number
  source_id: number
  chunk_type: string
  title: string
  content: string
  content_hash: string
  token_count: number
  embedding_id: string
  tags: string
  status: string
  created_at?: string
}

export interface AiArtifact {
  id: number
  project_id: number
  artifact_type: string
  title: string
  content_json: string
  source_refs: string
  agent_run_id: number | null
  confidence: number
  review_status: string
  reviewer_id: number
  review_comment: string
  imported_ref_type: string
  imported_ref_id: number | null
  created_at?: string
}

export interface KnowledgeHealth {
  unreviewed_artifacts: number
  deprecated_sources: number
  sourceless_chunks: number
  low_confidence_relations: number
  unreviewed_relations: number
  agent_approval_rate: number
  agent_avg_duration_ms: number
  agent_total_runs: number
}

export interface KnowledgeOverview {
  source_count: number
  chunk_count: number
  entity_count: number
  pending_artifact_count: number
  recent_sources: KnowledgeSource[]
  health: KnowledgeHealth
  // M2 RAG 健康指标
  rag_enabled: boolean
  embedding_model: string
  active_chunks: number
  embedded_chunks: number
  embedding_coverage: number | null
}

// ── M2 混合检索 ──

export interface KnowledgeSearchQuery {
  query: string
  chunk_type?: string
  top_k?: number
  mode?: 'hybrid' | 'keyword' | 'vector'
}

export interface KnowledgeSearchResult {
  chunk_id: number
  chunk_type: string
  title: string
  snippet: string
  score: number
  source_id: number
  source_name: string
}

export interface ReembedResult {
  total: number
  embedded: number
  skipped: number
}

export interface SearchHealth {
  rag_enabled: boolean
  embedding_model: string
  embedding_available: boolean
  vector_search_functional: boolean
  fallback_mode: string
  active_chunks: number
  embedded_chunks: number
  embedding_coverage: number | null
}

// ── M3 知识图谱 ──

export interface KnowledgeEntity {
  id: number
  project_id: number
  entity_type: string
  entity_key: string
  name: string
  description: string
  source_id: number | null
  source_title: string
  source_type: string
  business_ref_type: string
  business_ref_id: number | null
  confidence: number
  review_status: string
  metadata_json: string
  created_at: string | null
  updated_at: string | null
}

export interface KnowledgeRelation {
  id: number
  project_id: number
  from_entity_id: number
  relation_type: string
  to_entity_id: number
  confidence: number
  evidence_chunk_ids: string
  review_status: string
  metadata_json: string
  created_at: string | null
}

export interface GraphNode {
  id: string
  entity_type: string
  name: string
  group: string
  description: string
  confidence: number
  entity_id: number
}

export interface GraphEdge {
  source: string
  target: string
  relation_type: string
  confidence: number
}

export interface GraphView {
  nodes: GraphNode[]
  edges: GraphEdge[]
  extract_available: boolean
  unavailable_reason: string
}

// M3 实体列表精简视图（匹配后端 KnowledgeEntityBrief）
export interface KnowledgeEntityBrief {
  id: number
  entity_type: string
  entity_key: string
  name: string
  description: string
  confidence: number
  source_id: number | null
  source_title: string
  source_type: string
}

export interface KnowledgeEntityStats {
  total: number
  by_type: Record<string, number>
  missing_source: number
  /** Batch 132: 用例库全量（权威口径），用于"已入库/全量"展示 */
  test_case_total?: number
}

// M3 实体提取结果
export interface EntityExtractResult {
  extracted: number
  relations: number
  skipped: number
  message: string
}

// M3 关系列表分页包装
export interface KnowledgeRelationPage {
  items: KnowledgeRelation[]
  total: number
}

// M3 实体列表分页包装
export interface KnowledgeEntityPage {
  items: KnowledgeEntityBrief[]
  total: number
}

// ── M6 迭代知识包 ──

export interface KnowledgeIteration {
  id: number
  project_id: number
  iteration_name: string
  version: string
  start_date: string | null
  end_date: string | null
  status: string
  description: string
  metadata_json: string
  created_at: string | null
  updated_at: string | null
}

export interface KnowledgeSnapshot {
  id: number
  iteration_id: number
  snapshot_type: string
  data_json: string
  created_at: string | null
}

export interface CompareSnapshots {
  base_iteration_id: number
  base_iteration_name: string
  target_iteration_id: number
  target_iteration_name: string
  deltas: Record<string, any>
  trends: Record<string, any>
}

// ── M6 回归预测 ──

export interface RegressionPredictionItem {
  api_path: string
  module: string
  risk_score: number
  historical_defects: number
  suggested_test_cases: string[]
  affected_entities: string[]
}

export interface RegressionPrediction {
  items: RegressionPredictionItem[]
  total_analyzed: number
  high_risk_count: number
}

// ========== LLM-Wiki 知识库 / 差异对比 (VNext-1..3) ==========

export interface WikiConfig {
  wiki_enabled: boolean
  wiki_auto_ingest_enabled: boolean
  wiki_diff_enabled: boolean
  wiki_auto_create_artifact: boolean
  lanhu_mcp_enabled: boolean
}

export interface WikiRawSource {
  id: number
  project_id: number
  source_type: string
  source_ref: string
  title: string
  content_hash: string
  immutable_version: string
  status: string
  knowledge_source_id: number | null
  doc_id?: string
  version_id?: string
  page_id?: string
  business_ref_type?: string
  business_ref_id?: number | null
  content_md?: string
  metadata_json?: string
  created_at: string | null
  updated_at: string | null
}

export interface LanhuImportTarget {
  ingest_knowledge: boolean
  build_wiki: boolean
  extract_graph: boolean
}

export interface LanhuImportRequest {
  url: string
  description?: string
  target?: LanhuImportTarget
}

export interface LanhuImportResult {
  raw_source_id: number | null
  knowledge_source_id: number | null
  wiki_job_id: number | null
  extraction_status: string
  extraction_summary: string
}

export interface WikiIngestJob {
  id: number
  project_id: number
  raw_source_id: number
  status: string
  stage: string
  result_json?: string
  error_message?: string
  retry_count?: number
  created_at: string | null
  finished_at: string | null
}

export interface WikiPageBrief {
  id: number
  project_id: number
  page_type: string
  slug: string
  title: string
  version: number
  review_status: string
  confidence: number
  updated_at: string | null
}

export interface WikiPage extends WikiPageBrief {
  content_md: string
  frontmatter_json: string
  source_refs_json: string
  content_hash: string
  created_by_agent_run_id: number | null
  created_at: string | null
}

export interface WikiLink {
  id: number
  project_id: number
  from_page_id: number
  to_page_id: number
  link_type: string
  evidence_json: string
  confidence: number
}

export interface WikiDiffItem {
  id: number
  task_id: number
  project_id: number
  dimension: string
  diff_type: string
  severity: string
  title: string
  left_value: string
  right_value: string
  evidence_json: string
  suggestion: string
  review_status: string
  resolved_artifact_id: number | null
  created_at: string | null
}

export interface WikiDiffTaskBrief {
  id: number
  project_id: number
  title: string
  compare_type: string
  status: string
  summary_json: string
  created_at: string | null
  finished_at: string | null
}

export interface WikiDiffTask extends WikiDiffTaskBrief {
  left_ref_json: string
  right_ref_json: string
  error_message: string
  items: WikiDiffItem[]
}

export interface WikiDiffCreateRequest {
  title?: string
  compare_type?: string
  query: string
  left_kb_type?: string
  right_kb_type?: string
}

export interface WikiDiffCreateArtifactResult {
  artifact_id: number
  artifact_type: string
}

// ========== Wiki 健康体检 / Lint (VNext-6) ==========

export interface WikiLintRunRequest {
  project_id_override?: number | null
}

export interface WikiLintReportBrief {
  id: number
  project_id: number
  status: string
  summary_json: string
  created_at: string | null
  updated_at: string | null
}

export interface WikiLintIssue {
  id: number
  report_id: number
  project_id: number
  rule: string
  severity: string
  title: string
  description: string
  entity_type: string
  entity_id: number | null
  related_entity_json: string
  suggestion: string
  review_status: string
  resolved_artifact_id: number | null
  created_at: string | null
}

export interface WikiLintReport extends WikiLintReportBrief {
  error_message: string
  issues: WikiLintIssue[]
}

export interface WikiLintConvertRequest {
  issue_ids?: number[]
  artifact_type?: string
}

export interface WikiLintConvertResult {
  converted: number
  artifact_ids: number[]
}

// ========== Batch 27: ReleaseBundle / RequirementModule (项目球) ==========

export interface ReleaseBundleOut {
  id: number
  project_id: number
  name: string
  description: string
  client_version: string
  admin_version: string
  status: string
  release_date: string | null
  parent_bundle_id: number | null
  diff_summary: string
  global_navigation: string
  created_at: string | null
  updated_at: string | null
  requirement_url: string
  user_env_url: string
  api_spec_url: string
  admin_env_url: string
  environment_id: number | null
}

export interface ReleaseBundleListItem {
  id: number
  name: string
  client_version: string
  admin_version: string
  status: string
  release_date: string | null
  parent_bundle_id: number | null
  module_count: number
  page_count: number
  created_at: string | null
  updated_at: string | null
}

export interface ReleaseBundleVersionChain {
  id: number
  name: string
  client_version: string
  admin_version: string
  status: string
  release_date: string | null
  parent_bundle_id: number | null
}

export interface VersionDiffRequest {
  parent_bundle_id: number
  source_version?: string
}

export interface VersionDiffConfirmRequest {
  overrides?: Record<string, unknown> | null
}

export interface VersionDiffModuleChange {
  module_name: string
  parent_module_id?: number | null
  change: 'modified' | 'unchanged'
  new_pages: string[]
  modified_pages: string[]
  deleted_pages: string[]
  unchanged_pages: string[]
}

export interface VersionDiffResult {
  new_modules: string[]
  modified_modules: VersionDiffModuleChange[]
  deleted_modules: string[]
  unchanged_modules: string[]
  diff_confidence: number
  total_pages_diff: number
  warnings: string[]
}

export interface VersionDiffConfirmResult {
  created_modules: number
  module_ids: number[]
  module_names: string[]
}

// ── RequirementModule ──

export interface RequirementModuleOut {
  id: number
  project_id: number
  release_bundle_id: number
  name: string
  node_type: string
  platform: string
  lanhu_page_id: string
  change_type: string
  parent_module_id: number | null
  source_version: string
  description: string
  screenshot_urls: string
  has_visual_only_content: boolean
  page_interactions: string
  sort_order: number
  created_at: string | null
  updated_at: string | null
}

export interface RequirementModuleBrief {
  id: number
  name: string
  node_type: string
  platform: string
  change_type: string
  parent_module_id: number | null
  description: string
  created_at: string | null
}

export interface ModuleTreeNode {
  id: number
  name: string
  node_type: string
  platform: string
  change_type: string
  description: string
  lanhu_page_id: string
  page_interactions: string
  children: ModuleTreeNode[]
  child_count: number
}

export interface ModuleTreeResponse {
  bundle_id: number
  bundle_name: string
  client_version: string
  admin_version: string
  roots: ModuleTreeNode[]
  total_modules: number
  total_pages: number
  total_attachments: number
}

export interface ModuleTestSummaryOut {
  module_id: number
  module_name: string
  total_test_cases: number
  functional: number
  api: number
  automation: number
  coverage_rate: number
  last_run_status: string
  linked_case_ids: number[]
}

// ── ModuleAdminLink ──

export interface ModuleAdminLinkOut {
  id: number
  project_id: number
  client_module_id: number
  admin_module_id: number
  relation_type: string
  confidence: number
  evidence: string
  metadata_json: string
  created_at: string | null
}

// ── Interactions / Navigation ──

export interface GlobalNavItemOut {
  trigger: string
  target_page: string
  interaction_type: string
  coverage: number
  source_element: string
  description: string
}

export interface TestLinkingResult {
  linked_count: number
  relations_created: number
  by_strategy: Record<string, number>
  unmatched_cases: number[]
  warnings: string[]
}

export interface AttachmentExtractResultOut {
  total_attachments: number
  processed: number
  failed: number
  business_rules_created: number
  function_points_extracted: number
  errors: string[]
}

// ── Wiki Sync ──

export interface WikiSyncAvailability {
  available: boolean
  reason: string
  release_bundle_id: number | null
  release_bundle_name: string
  release_bundle_status: string
}

export interface WikiSyncResultOut {
  release_bundle_id: number
  raw_sources_created: number
  raw_sources_updated: number
  raw_sources_skipped: number
  coverage: Record<string, unknown>
  errors: string[]
}

export interface WikiSyncCoverage {
  total_pages: number
  synced_pages: number
  stale_pages: number
  missing_pages: number
  coverage_rate: number
}

export interface WikiTreeDiffOut {
  only_in_tree: string[]
  only_in_wiki: string[]
  in_both: number
  total_tree_pages: number
  total_wiki_pages: number
}

// ── Project Sphere Graph ──

export interface ProjectSphereNode {
  id: string
  name: string
  node_type: string
  parent_id: string | null
  version: string
  platform: string
  change_type: string
  metadata: Record<string, unknown>
}

export interface ProjectSphereEdge {
  source: string
  target: string
  relation_type: string
  confidence: number
  label: string
}

export interface ProjectSphereView {
  project_id: number
  project_name: string
  nodes: ProjectSphereNode[]
  edges: ProjectSphereEdge[]
  stats: Record<string, unknown>
}

// ========== Batch 167: 版本级三类型模块覆盖 ==========

export interface ModuleCoverageRow {
  module_id: number | null
  name: string
  platform: string
  change_type: string
  is_p0p1: boolean
  functional_count: number
  api_count: number
  ui_count: number
  functional_executed: number
  api_executed: number
  ui_executed: number
  covered: boolean
  executed_covered: boolean
  gap_types: string[]
}

export interface VersionCoverageOut {
  bundle_id: number
  bundle_name: string
  client_version: string
  admin_version: string
  total_modules: number
  covered_modules: number
  covered_rate: number
  covered_rate_percent: number
  executed_covered_modules: number
  executed_covered_rate: number
  executed_covered_rate_percent: number
  p0p1_modules: number
  p0p1_covered_modules: number
  target_rate: number
  target_rate_percent: number
  gate_passed: boolean
  rows: ModuleCoverageRow[]
}

export interface ExtractionQuality {
  document_id: number
  mode: string
  chunks: number
  truncated: boolean
  fallback: boolean
  module_count: number
  function_point_count: number
  warnings: string[]
  extraction_meta: string
}


