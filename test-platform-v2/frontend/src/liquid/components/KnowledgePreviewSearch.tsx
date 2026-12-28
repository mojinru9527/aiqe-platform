import { useState } from 'react'
import { useLiquidStore } from '../store'
import { Search, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { searchTestKnowledge, type KnowledgeSearchResponse } from '../apiKnowledge'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'

const SOURCE_LABELS: Record<string, { label: string; tone: 'accent' | 'success' | 'warning' | 'danger' | 'neutral' }> = {
  feedback_flywheel: { label: '历史线索', tone: 'neutral' },
  approved_relation: { label: '已审批关系', tone: 'success' },
  manual_rule: { label: '人工新增', tone: 'accent' },
  onboarding_review: { label: '认知校对', tone: 'accent' },
  approved_heal: { label: '自愈选择器', tone: 'success' },
  pack_baseline: { label: '初始规则', tone: 'neutral' },
  doc_chunk: { label: '文档切片', tone: 'accent' },
  rag_chunk: { label: 'RAG 检索', tone: 'accent' },
  wiki_page: { label: 'Wiki 页面', tone: 'accent' },
  defect_guard: { label: '缺陷防线', tone: 'danger' },
}

export function KnowledgePreviewSearch({ packSlug }: { packSlug: string }) {
  const { activeVersionId, activeEnvName } = useLiquidStore()
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<KnowledgeSearchResponse | null>(null)

  const handleSearch = async () => {
    const clean = query.trim()
    if (!clean) return
    setLoading(true)
    try {
      const res = await searchTestKnowledge({ pack_slug: packSlug, query: clean, top_k: 8, version_id: activeVersionId || undefined, environment: activeEnvName || 'test' })
      setResult(res)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '知识试搜失败')
    } finally {
      setLoading(false)
    }
  }

  return (
    <GlassPanel className="space-y-3 p-4 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-sm font-bold">
          <Sparkles className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
          <span>语义试搜：预览 Agent 规划时将召回的知识</span>
        </div>
        {result && (
          <GlassBadge tone="accent">
            命中 {result.items.length} 条 · 接口 {result.matched_endpoints.length} 个
          </GlassBadge>
        )}
      </div>
      <div className="flex gap-2">
        <div className="glass-sub flex flex-1 items-center gap-2 rounded-xl px-3 py-1.5">
          <Search className="size-3.5 shrink-0 opacity-60" aria-hidden="true" />
          <input
            aria-label="语义试搜测试需求"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void handleSearch()
            }}
            placeholder="输入一句测试需求，例如：聊天室撤回重连 / 资讯上线站点映射 / 鉴权响应头"
            className="w-full bg-transparent text-xs focus:outline-none"
          />
        </div>
        <GlassButton variant="primary" size="sm" disabled={!query.trim() || loading} onClick={() => void handleSearch()}>
          {loading ? '召回中…' : '试搜召回'}
        </GlassButton>
      </div>

      {result && (
        <div className="space-y-2">
          {result.items.length === 0 ? (
            <div className="glass-sub rounded-xl p-3 lg-muted">未召回到匹配的知识片段，请换个关键词或补充业务规则。</div>
          ) : (
            <div className="grid max-h-60 grid-cols-1 gap-2 overflow-y-auto pr-1 md:grid-cols-2">
              {result.items.map((it) => {
                const meta = SOURCE_LABELS[it.source] || { label: it.source, tone: 'neutral' as const }
                return (
                  <div key={`${it.source}-${it.id}`} className="glass-sub space-y-1 rounded-xl p-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <span className="min-w-0 font-semibold break-words">{it.title}</span>
                      <GlassBadge tone={meta.tone} className="shrink-0 whitespace-nowrap">
                        {meta.label} · {it.score}
                      </GlassBadge>
                    </div>
                    <p className="lg-muted line-clamp-2 break-words">{it.snippet}</p>
                  </div>
                )
              })}
            </div>
          )}
          {result.matched_endpoints.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-1">
              {result.matched_endpoints.map((ep, idx) => (
                <GlassBadge key={idx} tone="neutral" className="font-mono">
                  {String(ep.method || 'GET')} {String(ep.path || '')}
                </GlassBadge>
              ))}
            </div>
          )}
        </div>
      )}
    </GlassPanel>
  )
}
