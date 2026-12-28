import { useProjectActions } from '../projectAccess'
import { useMemo, useState } from 'react'
import { Plus, Search, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { createKnowledgeRule, revokeKnowledge } from '../apiKnowledge'
import { useLiquidStore } from '../store'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'

export interface KnowledgeRuleItem {
  id: string
  title: string
  detail: string
  sourceLabel: '评测反哺' | '认知校对' | '人工新增' | '初始导入'
  tone: 'accent' | 'success' | 'neutral'
  deletable?: boolean
}

const FILTERS: Array<'全部' | '评测反哺' | '人工新增' | '认知校对' | '初始导入'> = [
  '全部',
  '评测反哺',
  '人工新增',
  '认知校对',
  '初始导入',
]

export function KnowledgeRulesPanel({
  packSlug,
  rules,
  loading,
  onMutated,
}: {
  packSlug: string
  rules: KnowledgeRuleItem[]
  loading: boolean
  onMutated: () => void
}) {
  const { activeVersionId, activeEnvName } = useLiquidStore()
  const [keyword, setKeyword] = useState('')
  const [sourceFilter, setSourceFilter] = useState<'全部' | '评测反哺' | '人工新增' | '认知校对' | '初始导入'>('全部')
  const { execute, review } = useProjectActions()
  const [adding, setAdding] = useState(false)
  const [newTitle, setNewTitle] = useState('')
  const [newDetail, setNewDetail] = useState('')
  const [newRedline, setNewRedline] = useState(false)
  const [busy, setBusy] = useState(false)

  const filtered = useMemo(() => {
    const q = keyword.trim().toLowerCase()
    return rules.filter((r) => {
      if (sourceFilter !== '全部' && r.sourceLabel !== sourceFilter) return false
      if (!q) return true
      return r.title.toLowerCase().includes(q) || r.detail.toLowerCase().includes(q)
    })
  }, [rules, keyword, sourceFilter])

  const handleAdd = async () => {
    if (!newTitle.trim() || !packSlug) return
    setBusy(true)
    try {
      const saved = await createKnowledgeRule({
        environment: activeEnvName || 'test',
        pack_slug: packSlug,
        version_id: activeVersionId || undefined,
        title: newTitle.trim(),
        detail: newDetail.trim() || newTitle.trim(),
        redline: newRedline,
      })
      setNewTitle('')
      setNewDetail('')
      setNewRedline(false)
      setAdding(false)
      onMutated()
      toast.success(saved?.duplicate ? '相同资料已存在，无需重复保存'
        : saved?.learning?.some(c => c.status === 'pending') ? '已生成待审修订，通过评审后用于业务核对'
          : '已添加检索资料。业务判定需单独发布检查规则')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '新增规则失败')
    } finally {
      setBusy(false)
    }
  }

  const handleDelete = async (id: string) => {
    setBusy(true)
    try {
      await revokeKnowledge({ rule_id: id, pack_slug: packSlug, environment: activeEnvName || 'test',
        version_id: activeVersionId || undefined })
      onMutated()
      toast.success('已从当前范围撤销规则，历史记录保留')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '删除规则失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <GlassPanel className="space-y-3 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="whitespace-nowrap text-sm font-bold">业务规则与评测反哺</span>
        <div className="flex shrink-0 items-center gap-1.5">
          <GlassBadge tone="accent" className="shrink-0 whitespace-nowrap">{loading && rules.length === 0 ? '加载中' : `${filtered.length}/${rules.length} 条`}</GlassBadge>
          {execute && <GlassButton size="sm" className="shrink-0 whitespace-nowrap" onClick={() => setAdding((v) => !v)} title="新增规则">
            <Plus className="size-3" aria-hidden="true" />
            <span>{adding ? '收起' : '新增'}</span>
          </GlassButton>}
        </div>
      </div>

      {execute && adding && (
        <div className="glass-sub space-y-2 rounded-2xl p-3">
          <input
            aria-label="新规则标题"
            placeholder="规则标题，如：鉴权接口必须返回 nosniff 响应头"
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            className="glass-pill w-full rounded-xl px-2.5 py-1.5 text-xs focus:outline-none"
          />
          <textarea
            aria-label="新规则说明"
            rows={2}
            placeholder="前置条件、断言口径或误报说明…"
            value={newDetail}
            onChange={(e) => setNewDetail(e.target.value)}
            className="glass-pill w-full rounded-xl px-2.5 py-1.5 text-xs focus:outline-none"
          />
          <div className="flex items-center justify-between">
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={newRedline} onChange={(e) => setNewRedline(e.target.checked)} />
              <span>标记为红线规则</span>
            </label>
            <GlassButton variant="primary" size="sm" disabled={!newTitle.trim() || busy} onClick={() => void handleAdd()}>
              保存规则
            </GlassButton>
          </div>
        </div>
      )}

      <div className="space-y-2">
        <div className="glass-sub flex items-center gap-1.5 rounded-xl px-2.5 py-1.5">
          <Search className="size-3.5 shrink-0 opacity-60" aria-hidden="true" />
          <input
            type="text"
            aria-label="搜索业务规则"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            placeholder="搜索规则标题或说明…"
            className="w-full bg-transparent text-xs focus:outline-none"
          />
        </div>
        <div className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => (
            <button
              key={f}
              type="button"
              onClick={() => setSourceFilter(f)}
              className="rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-colors"
              style={{
                background: sourceFilter === f ? 'var(--lg-accent-soft)' : 'var(--lg-surface-subtle)',
                color: sourceFilter === f ? 'var(--lg-accent)' : 'var(--lg-muted)',
              }}
            >
              {f}
            </button>
          ))}
        </div>
      </div>

      {loading && rules.length === 0 ? (
        <div className="space-y-2" aria-label="规则加载中">
          {[1, 2, 3].map((k) => (
            <div key={k} className="glass-sub h-16 animate-pulse rounded-2xl opacity-60" />
          ))}
        </div>
      ) : filtered.length === 0 ? (
        <div className="glass-sub rounded-2xl p-3 lg-muted">
          {rules.length === 0 ? '暂无业务规则，可点击「新增」或测试后一键反哺沉淀。' : '未匹配到符合筛选条件的规则。'}
        </div>
      ) : (
        <div className="max-h-[440px] space-y-2 overflow-y-auto pr-1">
          {filtered.map((r) => (
            <div key={r.id} className="glass-sub space-y-1 rounded-2xl p-3">
              <div className="flex items-start justify-between gap-2 font-semibold">
                <span className="min-w-0 break-words">{r.title}</span>
                <div className="flex shrink-0 items-center gap-1">
                  <GlassBadge tone={r.tone} className="whitespace-nowrap">{r.sourceLabel}</GlassBadge>
                  {review && r.deletable && (
                    <button
                      type="button"
                      aria-label={`删除规则-${r.title}`}
                      disabled={busy}
                      onClick={() => void handleDelete(r.id)}
                      className="rounded p-0.5 opacity-60 hover:opacity-100"
                      style={{ color: 'var(--lg-danger)' }}
                    >
                      <Trash2 className="size-3" aria-hidden="true" />
                    </button>
                  )}
                </div>
              </div>
              <p className="lg-muted break-words">{r.detail}</p>
            </div>
          ))}
        </div>
      )}
    </GlassPanel>
  )
}
