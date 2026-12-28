import client from '@/api/client'

export interface KnowledgeSearchItem {
  id: string
  title: string
  snippet: string
  source: string
  score: number
  ref: string
}

export interface KnowledgeSearchResponse {
  query: string
  pack_slug: string
  items: KnowledgeSearchItem[]
  matched_endpoints: Array<{ method?: string; path?: string; summary?: string }>
  approved_selectors: Record<string, string>
  stats: Record<string, number>
}

export interface KnowledgeDocPreview {
  path: string
  title: string
  content: string
  truncated: boolean
  char_count: number
}

export const searchTestKnowledge = (body: { pack_slug: string; query: string; top_k?: number; version_id?: string; environment?: string }) =>
  client.post<unknown, KnowledgeSearchResponse>('/qa-agent/knowledge/search', body)

export const createKnowledgeRule = (body: { pack_slug: string; title: string; detail?: string; redline?: boolean; version_id?: string; environment?: string }) =>
  client.post<unknown, { id: string; title: string; detail: string; redline: boolean; duplicate?: boolean; learning?: { status?: string }[] }>('/qa-agent/knowledge/rules', body)

export const deleteKnowledgeRule = (ruleId: string) =>
  client.delete<unknown, { deleted: boolean; id: string }>(`/qa-agent/knowledge/rules/${encodeURIComponent(ruleId)}`)

export const previewKnowledgeDoc = (packSlug: string, docPath: string) =>
  client.get<unknown, KnowledgeDocPreview>('/qa-agent/knowledge/doc-preview', {
    params: { pack_slug: packSlug, doc_path: docPath },
  })

export const updateDefectStatus = (
  fingerprint: string,
  body: { pack_slug?: string; status: 'OPEN' | 'VERIFIED_FIXED' | 'WAIVED' | 'ENV_BLOCKED' | 'FIXED_PENDING_VERIFY'; note?: string },
) => client.patch<unknown, { fingerprint: string; status: string }>(`/qa-agent/defect-ledger/${encodeURIComponent(fingerprint)}`, body)

export const inheritDefaultAiProvider = () =>
  client.post<
    unknown,
    {
      id: number
      name: string
      default_model: string
      inherited: boolean
      already_configured: boolean
      connectivity?: { ok: boolean; latency_ms?: number; error?: string; model?: string }
    }
  >('/qa-agent/ai-providers/inherit-default')

interface EvidenceScope {
  pack_slug: string
  environment: string
  version_id?: string
}
export const effectiveKnowledge = (params: EvidenceScope) =>
  client.get<unknown, { items: Array<{ id: string; title: string; detail: string; source: string }> }>(
    '/qa-agent/knowledge/effective', { params },
  )

export const revokeKnowledge = (params: EvidenceScope & { rule_id: string }) =>
  client.post<unknown, { deleted: boolean }>('/qa-agent/knowledge/revoke', null, { params })
