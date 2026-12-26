import { useState } from 'react'
import { AlertTriangle, BookOpenCheck, ChevronDown, ChevronUp, FileCheck2 } from 'lucide-react'
import type { ClarificationQuestionItem } from '../typesProof'
import { GlassBadge } from '../primitives'

interface Props {
  questions: ClarificationQuestionItem[]
  packRulesApplied: string[]
  sourceDocSummary?: Record<string, unknown>
}

export function ClarificationBar({ questions, packRulesApplied, sourceDocSummary }: Props) {
  const [open, setOpen] = useState(true)
  const docName = String(sourceDocSummary?.filename || '').trim()
  const blockerCount = questions.filter((q) => q.severity === 'BLOCKER' && q.status !== 'CLARIFIED').length

  if (questions.length === 0 && packRulesApplied.length === 0 && !docName) return null

  return (
    <div
      className="space-y-2 rounded-2xl border p-3 text-xs"
      style={{ borderColor: 'var(--lg-border-outer)', background: 'var(--lg-surface-subtle)' }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {docName ? (
            <GlassBadge tone="success">
              <FileCheck2 className="mr-1 inline size-3" aria-hidden="true" />
              已关联文档：{docName}
            </GlassBadge>
          ) : (
            <GlassBadge tone="warning">仅手工摘要 · 未关联 PRD/原型</GlassBadge>
          )}
          {packRulesApplied.length > 0 && (
            <GlassBadge tone="accent">
              <BookOpenCheck className="mr-1 inline size-3" aria-hidden="true" />
              已碰撞项目知识规则 {packRulesApplied.length} 条：{packRulesApplied.join(' · ')}
            </GlassBadge>
          )}
          {questions.length > 0 && (
            <GlassBadge tone={blockerCount > 0 ? 'danger' : 'warning'}>
              <AlertTriangle className="mr-1 inline size-3" aria-hidden="true" />
              待澄清反问 {questions.length} 项{blockerCount > 0 ? `（阻塞 ${blockerCount}）` : ''}
            </GlassBadge>
          )}
        </div>
        {questions.length > 0 && (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="inline-flex items-center gap-1 text-[11px] font-medium lg-muted"
          >
            <span>{open ? '收起清单' : '展开澄清清单'}</span>
            {open ? <ChevronUp className="size-3.5" aria-hidden="true" /> : <ChevronDown className="size-3.5" aria-hidden="true" />}
          </button>
        )}
      </div>

      {open && questions.length > 0 && (
        <ul className="space-y-1.5 pt-1">
          {questions.map((q) => (
            <li
              key={q.question_id}
              className="rounded-xl px-2.5 py-1.5"
              style={{ background: 'var(--lg-surface-strong)' }}
            >
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-mono font-semibold">{q.question_id}</span>
                <GlassBadge tone={q.severity === 'BLOCKER' ? 'danger' : 'warning'}>
                  {q.severity === 'BLOCKER' ? '阻塞级' : '建议澄清'}
                </GlassBadge>
                <span className="font-medium">{q.question}</span>
              </div>
              <p className="mt-0.5 text-[11px] lg-muted">影响：{q.why_it_matters}</p>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
