import { useState } from 'react'
import { ChevronDown, ChevronUp, Sparkles } from 'lucide-react'

export interface PlanProvenance {
  choices?: { key: string; title: string; words: string[]; rationale?: string }[]
  mode?: string
  model_used?: string
  degraded_reason?: string
  rationale?: string
  knowledge_hits?: Array<{ id?: string; title?: string; source?: string; score?: number }>
  matched_endpoints_count?: number
  business_binding?: { sources?: Array<{ path: string; channel?: string }> }
}

export function PlanProvenanceBar({ provenance }: { provenance?: PlanProvenance | null }) {
  const [open, setOpen] = useState(false)
  if (!provenance || !provenance.mode) return null
  const hits = provenance.knowledge_hits || []
  const isLlm = provenance.mode === 'LLM_KNOWLEDGE_PLAN'
  const epCount = provenance.matched_endpoints_count ?? 0
  const sources = provenance.mode === 'BUSINESS_CHECK' ? provenance.business_binding?.sources : undefined
  const bound = [...new Set((sources ?? []).filter(s => (s.channel ?? 'api') === 'api').map(s => s.path))]

  return (
    <div className="min-w-0 space-y-1.5 text-xs [overflow-wrap:anywhere]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="glass-sub inline-flex max-w-full flex-wrap items-center gap-1.5 rounded-full px-3 py-1 transition-opacity hover:opacity-90"
        style={{ color: isLlm ? 'var(--lg-accent)' : 'var(--lg-muted)' }}
      >
        <Sparkles className="size-3 shrink-0" aria-hidden="true" />
        <span>
          {isLlm ? `LLM 规划 (${provenance.model_used || 'configured'})` : provenance.mode === 'CASE_TARGETED' ? '定向用例实测' : provenance.mode === 'BUSINESS_CHECK' ? '业务关系核验' : '规则规划'}
          {' · '}命中 {hits.length} 条知识{epCount > 0 ? ` · 检索到 ${epCount} 个接口` : ''}
          {sources && ` · 计划绑定 ${bound.length} 个接口`}
        </span>
        {open ? <ChevronUp className="size-3" aria-hidden="true" /> : <ChevronDown className="size-3" aria-hidden="true" />}
      </button>
      {open && (
        <div className="glass-sub space-y-1.5 rounded-xl p-3 text-xs">
          {provenance.rationale && <div className="font-medium">{provenance.rationale}</div>}
          {provenance.degraded_reason && <div className="lg-muted">{provenance.degraded_reason}</div>}
          {bound.length > 0 && (
            <div className="space-y-1">
              <div className="lg-muted">按计划列出接口。实际请求受前置条件和关联结果影响。</div>
              {bound.map(path => <div className="font-mono" key={path}>GET {path}</div>)}
            </div>
          )}
          {hits.length > 0 && (
            <div className="space-y-1 pt-1">
              {hits.map((h, i) => (
                <div key={`${h.id || i}`} className="flex items-center justify-between gap-2">
                  <span className="min-w-0 truncate">{h.title}</span>
                  <span className="lg-muted shrink-0 font-mono">{h.source}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
