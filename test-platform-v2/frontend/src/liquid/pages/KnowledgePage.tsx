import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Brain, Check, Download, FileCode2, ShieldCheck, X } from 'lucide-react'
import { toast } from 'sonner'
import { fetchQaPackDetail } from '@/api/qaAgent'
import { listHealProposals, listKnowledgeFeedback, reviewHealProposal } from '../api'
import { PackExtensionsCard } from '../components/PackExtensionsCard'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

export default function KnowledgePage() {
  const queryClient = useQueryClient()
  const { activePackSlug, setOnboardingOpen } = useLiquidStore()

  const { data: packDetail } = useQuery({
    queryKey: ['liquid-pack-detail', activePackSlug],
    queryFn: ({ signal }) => fetchQaPackDetail(activePackSlug, signal),
    enabled: Boolean(activePackSlug),
    retry: false,
  })

  const { data: healData } = useQuery({
    queryKey: ['liquid-heal-proposals', activePackSlug],
    queryFn: () => listHealProposals(activePackSlug),
    retry: false,
  })

  const { data: feedbackData } = useQuery({
    queryKey: ['liquid-knowledge-feedback', activePackSlug],
    queryFn: () => listKnowledgeFeedback({ pack_slug: activePackSlug }),
    retry: false,
  })

  const reviewMutation = useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: 'APPROVED' | 'REJECTED' }) =>
      reviewHealProposal(id, decision, decision === 'APPROVED' ? '已人工确认选择器有效' : '已驳回'),
    onSuccess: (updated) => {
      void queryClient.invalidateQueries({ queryKey: ['liquid-heal-proposals', activePackSlug] })
      toast.success(`自愈建议 ${updated.proposal_id} 已标记为 ${updated.status}`)
    },
    onError: (err: Error) => toast.error(err.message || '审批失败'),
  })

  const packRules = (packDetail?.sources?.business_rules || []).map((r) => ({
    id: r.id,
    title: r.title,
    detail: r.detail,
    sourceLabel: '初始导入',
    tone: 'neutral' as const,
  }))
  const persistedRules = (feedbackData?.items || []).map((fb) => {
    const src = String(fb.payload?.source || '')
    const isOnboarding = src === 'onboarding_review'
    return {
      id: `fb-${fb.id}`,
      title: fb.title,
      detail: String(fb.payload?.detail || `由 ${fb.applied_by} 反哺入库 (${fb.item_type})`),
      sourceLabel: isOnboarding ? '认知校对' : '评测反哺',
      tone: isOnboarding ? ('accent' as const) : ('success' as const),
    }
  })
  const rules = [...persistedRules, ...packRules]
  const docs = packDetail?.sources?.knowledge_docs || []
  const openapis = [...(packDetail?.sources?.openapi_files || []), ...(packDetail?.sources?.swagger_urls || [])]
  const proposals = healData?.items || []
  const bundle = healData?.approved_patch_bundle as { approved_count?: number; yaml_snippet?: string } | undefined

  const handleExportYaml = () => {
    const snippet = bundle?.yaml_snippet || ''
    if (!snippet) {
      toast.error('当前暂无已批准的 ui_map.yaml 补丁可导出')
      return
    }
    const blob = new Blob([snippet], { type: 'text/yaml' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${activePackSlug}_ui_map_patch.yaml`
    a.click()
    URL.revokeObjectURL(url)
  }

  return (
    <div className="space-y-4 text-xs">
      <GlassPanel className="flex flex-wrap items-center justify-between gap-3 p-5">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Brain className="size-5" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
            <h1 className="text-lg font-bold">项目知识库（业务规则 · 勘探索引 · 元素自愈审批）</h1>
          </div>
          <p className="lg-muted">
            区分初始导入与评测反哺溯源；所有元素自愈仅生成可审 Patch，严禁自动修改磁盘代码。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <GlassButton size="sm" onClick={handleExportYaml}>
            <Download className="size-3.5" aria-hidden="true" />
            <span>导出已批 ui_map.yaml 补丁 ({bundle?.approved_count ?? 0})</span>
          </GlassButton>
          <GlassButton variant="primary" size="sm" onClick={() => setOnboardingOpen(true)}>
            自动勘探 / 补充导入资料
          </GlassButton>
        </div>
      </GlassPanel>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <GlassPanel className="space-y-3 p-4">
          <div className="flex items-center justify-between">
            <span className="text-sm font-bold">业务规则与评测反哺</span>
            <GlassBadge tone="accent">{rules.length} 条</GlassBadge>
          </div>
          {rules.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">暂无业务规则，可在版本测试完成后一键反哺沉淀。</div>
          ) : (
            <div className="space-y-2">
              {rules.map((r) => (
                <div key={r.id} className="glass-sub space-y-1 rounded-2xl p-3">
                  <div className="flex items-center justify-between gap-2 font-semibold">
                    <span>{r.title}</span>
                    <GlassBadge tone={r.tone} className="shrink-0 whitespace-nowrap">{r.sourceLabel}</GlassBadge>
                  </div>
                  <p className="lg-muted">{r.detail}</p>
                </div>
              ))}
            </div>
          )}
        </GlassPanel>

        <GlassPanel className="space-y-3 p-4">
          <div className="flex items-center justify-between">
            <span className="text-sm font-bold">导入源与自动勘探索引</span>
            <GlassBadge tone="success">已就绪</GlassBadge>
          </div>
          <div className="space-y-2">
            {docs.map((d) => (
              <div key={d} className="glass-sub flex items-center justify-between gap-2 rounded-2xl p-3">
                <span className="truncate font-mono">{d}</span>
                <GlassBadge tone="neutral">文档源</GlassBadge>
              </div>
            ))}
            {openapis.map((s) => (
              <div key={s} className="glass-sub flex items-center justify-between gap-2 rounded-2xl p-3">
                <span className="truncate font-mono">{s}</span>
                <GlassBadge tone="accent">OpenAPI</GlassBadge>
              </div>
            ))}
            {docs.length === 0 && openapis.length === 0 && (
              <div className="glass-sub rounded-2xl p-3 lg-muted">尚未绑定文档源，点击右上角运行自动勘探。</div>
            )}
          </div>
        </GlassPanel>

        <GlassPanel className="space-y-3 p-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-sm font-bold">
              <FileCode2 className="size-4" style={{ color: 'var(--lg-warning)' }} aria-hidden="true" />
              <span>自愈元素审批队列</span>
            </div>
            <GlassBadge tone="warning">零自动写盘</GlassBadge>
          </div>
          {proposals.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">当前无待审自愈选择器建议。</div>
          ) : (
            <div className="space-y-2">
              {proposals.map((p) => (
                <div key={p.proposal_id} className="glass-sub space-y-2 rounded-2xl p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold">{p.page_ref}.{p.control_ref}</span>
                    <GlassBadge tone={p.status === 'APPROVED' ? 'success' : p.status === 'REJECTED' ? 'danger' : 'warning'}>
                      {p.status}
                    </GlassBadge>
                  </div>
                  <div className="rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-code-bg)' }}>
                    {p.old_selector} → {p.new_selector}
                  </div>
                  {p.status === 'PENDING_REVIEW' && (
                    <div className="flex justify-end gap-1.5">
                      <GlassButton
                        variant="success"
                        size="sm"
                        disabled={reviewMutation.isPending}
                        onClick={() => reviewMutation.mutate({ id: p.proposal_id, decision: 'APPROVED' })}
                      >
                        <Check className="size-3" aria-hidden="true" />
                        <span>批准</span>
                      </GlassButton>
                      <GlassButton
                        variant="danger"
                        size="sm"
                        disabled={reviewMutation.isPending}
                        onClick={() => reviewMutation.mutate({ id: p.proposal_id, decision: 'REJECTED' })}
                      >
                        <X className="size-3" aria-hidden="true" />
                        <span>拒绝</span>
                      </GlassButton>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
          {bundle?.yaml_snippet && (
            <div className="glass-sub space-y-1 rounded-2xl p-3">
              <div className="flex items-center gap-1 font-semibold">
                <ShieldCheck className="size-3.5" style={{ color: 'var(--lg-success)' }} aria-hidden="true" />
                <span>已批 ui_map.yaml 补丁预览</span>
              </div>
              <pre className="max-h-36 overflow-auto rounded-xl p-2 font-mono" style={{ background: 'var(--lg-code-bg)' }}>
                {bundle.yaml_snippet}
              </pre>
            </div>
          )}
        </GlassPanel>
      </div>
      <PackExtensionsCard />
    </div>
  )
}
