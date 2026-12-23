import { useState } from 'react'
import { Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { submitOrchestrateFeedback } from '../api'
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
  checked: boolean
}

const INITIAL_ITEMS: CandidateItem[] = [
  { id: 'fb-1', item_type: 'rule', title: '关键配置接口保存前必须校验 ETag 乐观锁', checked: true },
  { id: 'fb-2', item_type: 'automation', title: '将本版本核心冒烟与断网恢复沉淀为版本必跑回归', checked: true },
  { id: 'fb-3', item_type: 'element', title: '同步自愈元素选择器建议至知识库（零自动写盘）', checked: true },
]

export function KnowledgeFlywheelCard({ sessionId, versionId, onApplied }: Props) {
  const [items, setItems] = useState<CandidateItem[]>(INITIAL_ITEMS)
  const [submitting, setSubmitting] = useState(false)
  const [doneCount, setDoneCount] = useState<number | null>(null)

  const toggle = (id: string) => {
    setItems((prev) => prev.map((it) => (it.id === id ? { ...it, checked: !it.checked } : it)))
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
        items: selected.map((s) => ({ item_type: s.item_type, title: s.title, payload: { source: 'version_workspace' } })),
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
        <div className="flex items-center gap-1.5 font-bold text-sm">
          <Sparkles className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
          <span>评测成果一键反哺知识库（越测越懂你的项目）</span>
        </div>
        {doneCount !== null && <GlassBadge tone="success">已入库 {doneCount} 条</GlassBadge>}
      </div>

      <div className="space-y-2">
        {items.map((item) => (
          <label key={item.id} className="glass-sub flex cursor-pointer items-center justify-between gap-2 rounded-2xl px-3 py-2">
            <div className="flex items-center gap-2">
              <input type="checkbox" checked={item.checked} onChange={() => toggle(item.id)} />
              <span>{item.title}</span>
            </div>
            <GlassBadge tone="accent">{item.item_type}</GlassBadge>
          </label>
        ))}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-2.5" style={{ borderColor: 'var(--lg-border-outer)' }}>
        <span className="lg-muted">安全承诺：元素自愈仅更新知识库与审批队列，绝不自动改磁盘代码。</span>
        <GlassButton variant="primary" size="sm" disabled={submitting} onClick={() => void handleCommit()}>
          <Sparkles className="size-3.5" aria-hidden="true" />
          <span>{submitting ? '入库中…' : '一键反哺入库'}</span>
        </GlassButton>
      </div>
    </GlassPanel>
  )
}
