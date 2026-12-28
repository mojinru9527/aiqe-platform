import { useProjectActions } from '../projectAccess'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Plus, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { getFeedbackCandidates, submitOrchestrateFeedback } from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'

interface Props {
  sessionId: string
  versionId: string
  onApplied: (count: number) => void
}

interface CandidateItem {
  id: string
  item_type: 'rule' | 'automation' | 'element'
  title: string
  detail: string
  payload: Record<string, unknown>
  checked: boolean
}

export function KnowledgeFlywheelCard({ sessionId, versionId, onApplied }: Props) {
  const { execute } = useProjectActions()
  const [items, setItems] = useState<CandidateItem[]>([])
  const [customTitle, setCustomTitle] = useState('')
  const [customType, setCustomType] = useState<'rule' | 'automation' | 'element'>('rule')
  const [submitting, setSubmitting] = useState(false)
  const [doneCount, setDoneCount] = useState<number | null>(null)

  const { data: candidatesRes, isLoading } = useQuery({
    queryKey: ['liquid-feedback-candidates', sessionId],
    queryFn: () => getFeedbackCandidates(sessionId),
    enabled: Boolean(sessionId),
    retry: false,
  })

  useEffect(() => {
    const raw = candidatesRes?.items || []
    setItems(
      raw.map((c) => ({
        id: c.candidate_id,
        item_type: c.item_type,
        title: c.title,
        detail: c.detail,
        payload: c.payload || {},
        checked: true,
      })),
    )
    setDoneCount(null)
  }, [candidatesRes])

  const toggle = (id: string) => {
    setItems((prev) => prev.map((it) => (it.id === id ? { ...it, checked: !it.checked } : it)))
  }

  const handleAddCustom = () => {
    const clean = customTitle.trim()
    if (!clean) return
    setItems((prev) => [
      ...prev,
      {
        id: `custom-${Date.now()}`,
        item_type: customType,
        title: clean,
        detail: '人工补充沉淀规则',
        payload: { source: 'manual_flywheel' },
        checked: true,
      },
    ])
    setCustomTitle('')
  }

  const handleCommit = async () => {
    const selected = items.filter((it) => it.checked)
    if (!sessionId) {
      toast.error('请先选择或运行一个评测会话再反哺知识库')
      return
    }
    if (selected.length === 0) {
      toast.error('请至少勾选一条反哺条目')
      return
    }
    setSubmitting(true)
    try {
      const res = await submitOrchestrateFeedback(sessionId, {
        version_id: versionId || undefined,
        items: selected.map((s) => ({
          item_type: s.item_type,
          title: s.title,
          payload: { ...s.payload, detail: s.detail, source: s.payload.source || 'version_workspace' },
        })),
      })
      setDoneCount(res.applied_count)
      onApplied(res.applied_count)
      toast.success(`已成功反哺 ${res.applied_count} 条资产到项目知识库`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '反哺知识库失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <GlassPanel className="space-y-3.5 p-5 text-xs" style={{ borderColor: 'var(--lg-accent)' }}>
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-sm font-bold">
          <Sparkles className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
          <span>评测成果一键反哺知识库</span>
        </div>
        {doneCount !== null && <GlassBadge tone="success">已入库 {doneCount} 条</GlassBadge>}
      </div>

      {isLoading ? (
        <div className="glass-sub rounded-2xl p-3 text-center lg-muted">正在从当前评测会话提取真实反哺候选项…</div>
      ) : items.length === 0 ? (
        <div className="glass-sub rounded-2xl p-3 text-center lg-muted">
          当前会话暂无自动提取条目。
        </div>
      ) : (
        <div className="space-y-2">
          {items.map((item) => (
            <label key={item.id} className="glass-sub flex cursor-pointer items-center justify-between gap-2 rounded-2xl px-3 py-2">
              <div className="flex items-center gap-2">
                <input type="checkbox" disabled={!execute} checked={item.checked} onChange={() => toggle(item.id)} />
                <div>
                  <div className="font-medium">{item.title}</div>
                  {item.detail && <div className="lg-muted">{item.detail}</div>}
                </div>
              </div>
              <GlassBadge tone="accent">{item.item_type}</GlassBadge>
            </label>
          ))}
        </div>
      )}

      {execute && <><div className="flex flex-wrap gap-2">
        <select
          aria-label="自定义反哺类型"
          value={customType}
          onChange={(e) => setCustomType(e.target.value as CandidateItem['item_type'])}
          className="glass-pill rounded-full px-3 py-1.5 text-xs"
        >
          <option value="rule">rule</option>
          <option value="automation">automation</option>
          <option value="element">element</option>
        </select>
        <input
          aria-label="补充反哺规则" disabled={!sessionId}
          placeholder={sessionId ? "手动补充一条经验规则或回归断言…" : "请先选择一个测试会话"}
          value={customTitle}
          onChange={(e) => setCustomTitle(e.target.value)}
          className="glass-sub min-w-[200px] flex-1 rounded-full px-3 py-1.5 text-xs focus:outline-none"
        />
        <GlassButton size="sm" disabled={!sessionId || !customTitle.trim()} onClick={handleAddCustom}>
          <Plus className="size-3.5" aria-hidden="true" />
          <span>添加</span>
        </GlassButton>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-2.5" style={{ borderColor: 'var(--lg-border-outer)' }}>
        <span className="lg-muted">这些条目作为项目经验保存。要改变业务判定，请在项目知识库中提交规则并评审。</span>
        <GlassButton variant="primary" size="sm" disabled={!sessionId || submitting || !items.some(item => item.checked)} onClick={() => void handleCommit()}>
          <Sparkles className="size-3.5" aria-hidden="true" />
          <span>{submitting ? '入库中…' : '一键反哺入库'}</span>
        </GlassButton>
      </div></>}
    </GlassPanel>
  )
}
