import api from './client'
import type {
  KnowledgeChunk,
  KnowledgeOverview,
  KnowledgePage,
  KnowledgeSearchQuery,
  KnowledgeSearchResult,
  KnowledgeSource,
  ReembedResult,
  SearchHealth,
} from '@/types'

// 说明：axios 拦截器已拆包 {code,msg,data}，并自动附带 X-Project-Id 头，
// 因此这里返回的即是 data，无需再传 project_id。

export async function fetchKnowledgeOverview(signal?: AbortSignal): Promise<KnowledgeOverview> {
  if (signal) return api.get('/knowledge/overview', { signal })
  return api.get('/knowledge/overview')
}

export interface VersionKnowledgeRecord {
  id: number
  task_id: number
  version: string
  title: string
  summary: string
  coverage: { pass?: number; fail?: number; skip?: number; blocked?: number }
  verdict: string
  risk: unknown
  plan_summary: unknown
  defect_count: number
  created_at: string | null
}

export async function fetchVersionKnowledge(signal?: AbortSignal): Promise<VersionKnowledgeRecord[]> {
  return api.get('/knowledge/version-records', signal ? { signal } : undefined)
}

export async function fetchKnowledgeSources(params: {
  source_type?: string
  para_category?: string
  knowledge_domain?: string
  status?: string
  keyword?: string
  page?: number
  page_size?: number
}): Promise<KnowledgePage<KnowledgeSource>> {
  return api.get('/knowledge/sources', { params })
}

export async function fetchKnowledgeSource(id: number): Promise<KnowledgeSource> {
  return api.get(`/knowledge/sources/${id}`)
}

export async function fetchSourceChunks(sourceId: number): Promise<KnowledgeChunk[]> {
  return api.get(`/knowledge/sources/${sourceId}/chunks`)
}

export async function verifyKnowledgeSource(sourceId: number): Promise<KnowledgeSource> {
  return api.post(`/knowledge/sources/${sourceId}/verify`)
}

export async function classifyKnowledgeSource(
  sourceId: number,
  body: { para_category?: string; knowledge_domain?: string },
): Promise<KnowledgeSource> {
  return api.patch(`/knowledge/sources/${sourceId}/classify`, body)
}

// ── M2 混合检索 ──

export async function searchKnowledge(
  body: KnowledgeSearchQuery,
): Promise<KnowledgeSearchResult[]> {
  return api.post('/knowledge/search', body)
}

export async function reembedKnowledge(): Promise<ReembedResult> {
  return api.post('/knowledge/reembed')
}

export async function fetchSearchHealth(): Promise<SearchHealth> {
  return api.get('/knowledge/search/health')
}

// ── 灵感捕获 ──

export async function captureInsight(body: {
  title: string
  content: string
  source_url?: string
  tags?: string[]
}): Promise<{ id: number; title: string; status: string }> {
  return api.post('/knowledge/capture', body)
}

// ── 业务知识地图（vNext 自然语言测试底座）──

export interface BusinessKnowledgeCard {
  id: number
  card_type: string
  title: string
  module_name: string
  source_ref: string
  excerpt: string
  tags: string[]
  updated_at: string | null
}

export interface BusinessKnowledgeList {
  items: BusinessKnowledgeCard[]
  counts: Record<string, number>
  pillars: Record<string, boolean>
  readiness_score: number
}

export async function fetchBusinessKnowledgeCards(cardType?: string): Promise<BusinessKnowledgeList> {
  return api.get('/knowledge/business-cards', { params: cardType ? { card_type: cardType } : undefined })
}

export async function upsertBusinessKnowledgeCard(body: {
  card_type: 'domain_glossary' | 'page_spec' | 'user_journey' | 'business_rule'
  title: string
  content: string
  module_name?: string
  tags?: string[]
}): Promise<{ source_id: number | null; card_type: string; title: string; chunks_created: number; deduplicated: boolean }> {
  return api.post('/knowledge/business-cards', body)
}

export async function syncPackToKnowledge(packSlug = 'demo-webapp'): Promise<{
  pack_slug: string
  synced_sources: number
  total_chunks: number
  api_services: number
  business_rules: number
}> {
  return api.post('/knowledge/sync-pack', { pack_slug: packSlug })
}

export function uploadKnowledgeXmind(file: File): Promise<{
  path_count: number
  total_chunks: number
  deduplicated: boolean
}> {
  const data = new FormData()
  data.append('file', file)
  return api.post('/knowledge/import-xmind', data)
}

export async function importXmindDirectoryToKnowledge(body: {
  directory_path: string
  dry_run?: boolean
  max_files?: number
}): Promise<{
  directory: string
  dry_run: boolean
  matched_count: number
  skipped_count: number
  imported_sources: number
  total_chunks: number
  matched: Array<{ file_name: string; root_title: string; path_count: number; match_reason: string }>
}> {
  return api.post('/knowledge/import-xmind-dir', body)
}

export async function discoverPageToKnowledge(body: {
  url: string
  client_target?: string
  module_name?: string
  title?: string
}): Promise<{
  source_id: number | null
  title: string
  final_url: string
  http_status: number
  interactive_count: number
}> {
  return api.post('/knowledge/discover-page', body)
}

export async function syncLanhuToKnowledge(body?: { job_id?: number; limit?: number }): Promise<{
  scanned_pages: number
  synced_sources: number
  total_chunks: number
}> {
  return api.post('/knowledge/sync-lanhu', body ?? {})
}
