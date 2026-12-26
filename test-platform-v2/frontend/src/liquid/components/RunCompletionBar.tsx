import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { BookPlus, Check, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { crystallizeUnifiedRun, submitUnifiedRunFeedback } from '../apiRuns'

interface Props {
  runId: string
}

export function RunCompletionBar({ runId }: Props) {
  const qc = useQueryClient()
  const [crystallizing, setCrystallizing] = useState(false)
  const [feeding, setFeeding] = useState(false)
  const [fedCount, setFedCount] = useState<number | null>(null)

  const handleCrystallize = async () => {
    setCrystallizing(true)
    try {
      const res = await crystallizeUnifiedRun(runId, { promote_to_pack: false })
      toast.success(`已结晶为回归套件草稿：${res.suite_id}（${res.step_count} 步）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '结晶失败')
    } finally {
      setCrystallizing(false)
    }
  }

  const handleFeedback = async () => {
    setFeeding(true)
    try {
      const res = await submitUnifiedRunFeedback(runId)
      setFedCount(res.applied_count)
      void qc.invalidateQueries({ queryKey: ['liquid-knowledge-feedback'] })
      toast.success(`已沉淀 ${res.applied_count} 条业务规则，将在下次规划时自动注入 LLM`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '沉淀失败')
    } finally {
      setFeeding(false)
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-4 pt-1">
      <button
        type="button"
        disabled={crystallizing}
        onClick={() => void handleCrystallize()}
        className="inline-flex items-center gap-1.5 text-xs font-medium hover:underline disabled:opacity-50"
        style={{ color: 'var(--lg-accent)' }}
      >
        <Sparkles className="size-3.5" aria-hidden="true" />
        <span>{crystallizing ? '结晶中…' : '一键结晶为回归套件'}</span>
      </button>
      <button
        type="button"
        disabled={feeding || fedCount !== null}
        onClick={() => void handleFeedback()}
        className="inline-flex items-center gap-1.5 text-xs font-medium hover:underline disabled:opacity-60"
        style={{ color: fedCount !== null ? 'var(--lg-success)' : 'var(--lg-text)' }}
      >
        {fedCount !== null ? (
          <Check className="size-3.5" aria-hidden="true" />
        ) : (
          <BookPlus className="size-3.5" aria-hidden="true" />
        )}
        <span>
          {feeding ? '沉淀中…' : fedCount !== null ? `已沉淀 ${fedCount} 条规则` : '沉淀为业务规则'}
        </span>
      </button>
    </div>
  )
}
