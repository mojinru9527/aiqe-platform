import { useProjectActions } from '../projectAccess'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Brain, Check, Download, FileCode2, ShieldCheck, X } from 'lucide-react'
import { toast } from 'sonner'
import { useAuthStore } from '@/stores/auth'
import { fetchQaPackDetail } from '@/api/qaAgent'
import { listHealProposals, reviewHealProposal } from '../api'
import { effectiveKnowledge, previewKnowledgeDoc, type KnowledgeDocPreview } from '../apiKnowledge'
import { BusinessKnowledge } from '../components/BusinessKnowledge'
import { KnowledgeDocPreviewModal } from '../components/KnowledgeDocPreviewModal'
import { KnowledgePreviewSearch } from '../components/KnowledgePreviewSearch'
import { KnowledgeRulesPanel, type KnowledgeRuleItem } from '../components/KnowledgeRulesPanel'
import { PackExtensionsCard } from '../components/PackExtensionsCard'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

export default function KnowledgePage() {
  const project = useAuthStore(s => s.currentProjectId)
  const { activePackSlug, activeEnvName, activeVersionId } = useLiquidStore()
  return <ScopedKnowledge key={[project, activePackSlug, activeEnvName, activeVersionId].join('/')} project={project} />
}

function ScopedKnowledge({ project }: { project: number | null }) {
  const { execute, onboard } = useProjectActions()
  const queryClient = useQueryClient()
  const { activePackSlug, activeEnvName, activeVersionId, openOnboarding } = useLiquidStore()
  const [previewDoc, setPreviewDoc] = useState<KnowledgeDocPreview | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)

  const { data: packDetail, isLoading: packLoading } = useQuery({
    queryKey: ['liquid-pack-detail', activePackSlug, project],
    queryFn: ({ signal }) => fetchQaPackDetail(activePackSlug, signal),
    enabled: Boolean(activePackSlug),
    staleTime: 30_000,
    retry: false,
  })

  const { data: healData, isLoading: healLoading } = useQuery({
    queryKey: ['liquid-heal-proposals', activePackSlug, project],
    queryFn: () => listHealProposals(activePackSlug),
    enabled: Boolean(activePackSlug),
    staleTime: 30_000,
    retry: false,
  })

  const { data: feedbackData, isLoading: feedbackLoading } = useQuery({
    queryKey: ['liquid-knowledge-feedback', activePackSlug, activeEnvName, activeVersionId, project],
    queryFn: () => effectiveKnowledge({
      pack_slug: activePackSlug, environment: activeEnvName || 'test', version_id: activeVersionId || undefined,
    }),
    enabled: Boolean(activePackSlug),
    staleTime: 30_000,
    retry: false,
  })

  const reviewMutation = useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: 'APPROVED' | 'REJECTED' }) =>
      reviewHealProposal(id, decision, decision === 'APPROVED' ? '已人工确认选择器有效' : '已驳回'),
    onSuccess: (updated) => {
      void queryClient.invalidateQueries({ queryKey: ['liquid-heal-proposals', activePackSlug, project] })
      toast.success(`自愈建议 ${updated.proposal_id} 已标记为 ${updated.status}`)
    },
    onError: (err: Error) => toast.error(err.message || '审批失败'),
  })

  const openDocPreview = async (docPath: string) => {
    setPreviewDoc(null)
    setPreviewLoading(true)
    try {
      const res = await previewKnowledgeDoc(activePackSlug, docPath)
      setPreviewDoc(res)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '预览文档失败')
    } finally {
      setPreviewLoading(false)
    }
  }

  const rules: KnowledgeRuleItem[] = (feedbackData?.items || []).map((item) => ({
    id: item.id, title: item.title, detail: item.detail,
    sourceLabel: item.source === 'manual_rule' ? '人工新增' : item.source === 'onboarding_review'
      ? '认知校对' : item.source === 'pack_baseline' ? '初始导入' : '评测反哺',
    tone: item.source === 'manual_rule' ? 'accent' : 'neutral',
    deletable: item.source !== 'approved_heal',
  }))
  const docs = packDetail?.sources?.knowledge_docs || []
  const openapis = [...(packDetail?.sources?.openapi_files || []), ...(packDetail?.sources?.swagger_urls || [])]
  const proposals = healData?.items || []
  const bundle = healData?.approved_patch_bundle as { approved_count?: number; yaml_snippet?: string } | undefined
  const approvedCount = bundle?.approved_count ?? 0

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
          <p className="lg-muted">导入需求和接口，复核业务关系，查看测试观察与变更历史。</p>
        </div>
        <div className="flex items-center gap-2">
          <GlassButton size="sm" disabled={approvedCount === 0} title={approvedCount === 0 ? '暂无已批准的自愈补丁可导出' : '导出已批准的 ui_map.yaml 补丁'} onClick={handleExportYaml}>
            <Download className="size-3.5" aria-hidden="true" />
            <span>导出已批 ui_map.yaml 补丁 ({approvedCount})</span>
          </GlassButton>
          {onboard && <GlassButton variant="primary" size="sm" onClick={() => openOnboarding('supplement')}>
            自动勘探 / 补充导入资料
          </GlassButton>}
        </div>
      </GlassPanel>

      {activePackSlug && <BusinessKnowledge key={["business", activePackSlug, activeEnvName, activeVersionId].join('/')}
        scope={{ pack_slug: activePackSlug, version_id: activeVersionId || undefined, environment: activeEnvName || 'test' }} />}
      {activePackSlug && <KnowledgePreviewSearch key={[activePackSlug, activeEnvName, activeVersionId].join('/')} packSlug={activePackSlug} />}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <KnowledgeRulesPanel
          packSlug={activePackSlug}
          rules={rules}
          loading={packLoading || feedbackLoading}
          onMutated={() => {
            void queryClient.invalidateQueries({ queryKey: ['liquid-knowledge-feedback', activePackSlug] })
            void queryClient.invalidateQueries({ queryKey: ['liquid-business', project] })
          }}
        />

        <GlassPanel className="space-y-3 p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm font-bold">导入源与自动勘探索引</span>
            <GlassBadge tone={packLoading ? 'neutral' : docs.length + openapis.length > 0 ? 'success' : 'neutral'} className="shrink-0 whitespace-nowrap">
              {packLoading ? '加载中' : docs.length + openapis.length > 0 ? `${docs.length + openapis.length} 项` : '未绑定'}
            </GlassBadge>
          </div>
          {packLoading ? (
            <div className="space-y-2">{[1, 2].map((k) => <div key={k} className="glass-sub h-11 animate-pulse rounded-2xl opacity-60" />)}</div>
          ) : (
            <div className="max-h-[480px] space-y-2 overflow-y-auto pr-1">
              {docs.map((d) => (
                <button key={d} type="button" title={`${d}（点击预览正文）`} onClick={() => void openDocPreview(d)} className="glass-sub flex w-full items-center justify-between gap-2 rounded-2xl p-3 text-left transition-opacity hover:opacity-90">
                  <span className="min-w-0 flex-1 truncate font-mono">{d}</span>
                  <GlassBadge tone="neutral" className="shrink-0 whitespace-nowrap">文档源</GlassBadge>
                </button>
              ))}
              {openapis.map((s) => (
                <div key={s} title={s} className="glass-sub flex items-center justify-between gap-2 rounded-2xl p-3">
                  <span className="min-w-0 flex-1 truncate font-mono">{s}</span>
                  <GlassBadge tone="accent" className="shrink-0 whitespace-nowrap">OpenAPI</GlassBadge>
                </div>
              ))}
              {docs.length === 0 && openapis.length === 0 && (
                <div className="glass-sub rounded-2xl p-3 lg-muted">{onboard ? '尚未绑定文档源，点击右上角补充导入或运行自动勘探。' : '尚未绑定文档源，请联系项目负责人。'}</div>
              )}
            </div>
          )}
        </GlassPanel>

        <GlassPanel className="space-y-3 p-4">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-sm font-bold">
              <FileCode2 className="size-4 shrink-0" style={{ color: 'var(--lg-warning)' }} aria-hidden="true" />
              <span>自愈元素审批队列</span>
            </div>
            <GlassBadge tone="warning" className="shrink-0 whitespace-nowrap">零自动写盘</GlassBadge>
          </div>
          {healLoading ? (
            <div className="glass-sub h-16 animate-pulse rounded-2xl opacity-60" />
          ) : proposals.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">当前无待审自愈选择器建议。</div>
          ) : (
            <div className="max-h-[420px] space-y-2 overflow-y-auto pr-1">
              {proposals.map((p) => (
                <div key={p.proposal_id} className="glass-sub space-y-2 rounded-2xl p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold">{p.page_ref}.{p.control_ref}</span>
                    <GlassBadge tone={p.status === 'APPROVED' ? 'success' : p.status === 'REJECTED' ? 'danger' : 'warning'} className="shrink-0 whitespace-nowrap">{p.status}</GlassBadge>
                  </div>
                  <div className="break-all rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-code-bg)' }}>
                    {p.old_selector} → {p.new_selector}
                  </div>
                  {execute && p.status === 'PENDING_REVIEW' && (
                    <div className="flex justify-end gap-1.5">
                      <GlassButton variant="success" size="sm" disabled={reviewMutation.isPending} onClick={() => reviewMutation.mutate({ id: p.proposal_id, decision: 'APPROVED' })}>
                        <Check className="size-3" aria-hidden="true" /><span>批准</span>
                      </GlassButton>
                      <GlassButton variant="danger" size="sm" disabled={reviewMutation.isPending} onClick={() => reviewMutation.mutate({ id: p.proposal_id, decision: 'REJECTED' })}>
                        <X className="size-3" aria-hidden="true" /><span>拒绝</span>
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
              <pre className="max-h-36 overflow-auto rounded-xl p-2 font-mono" style={{ background: 'var(--lg-code-bg)' }}>{bundle.yaml_snippet}</pre>
            </div>
          )}
        </GlassPanel>
      </div>
      <PackExtensionsCard />
      <KnowledgeDocPreviewModal doc={previewDoc} loading={previewLoading} onClose={() => { setPreviewDoc(null); setPreviewLoading(false) }} />
    </div>
  )
}
