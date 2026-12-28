import { useProjectActions } from '../projectAccess'
import { assertionCounts } from '../assertionResult'
import { AssertionCounts } from './AssertionStatus'
import { runStatus } from '../runStatus'
import { useState, type KeyboardEvent } from 'react'
import { ArrowUp, Check, ChevronDown, ChevronUp, Monitor, Pause, Play, Square, X } from 'lucide-react'
import { type UnifiedRunClarification, type UnifiedRunStepRecord } from '../apiRuns'
import { PlanProvenanceBar, type PlanProvenance } from './PlanProvenanceBar'
import { RunCompletionBar } from './RunCompletionBar'

import { BusinessClarification } from './BusinessClarification'
import type { ReactNode } from 'react'

interface Props {
  children?: ReactNode
  runId: string
  title: string
  status: string
  releaseVerdict?: string
  environment: string
  clientTargets: string[]
  steps: UnifiedRunStepRecord[]
  subGoals?: Array<{ sub_goal_id: string; title: string; mode: string; target_ref: string; risk_level?: string }>
  findings?: Array<Record<string, unknown>>
  failureError?: string
  canCrystallize?: boolean
  hasFeedbackCandidates?: boolean
  provenance?: PlanProvenance | null
  selectedStepIdx: number
  clarifications: UnifiedRunClarification[]
  summaryText: string
  screenVisible: boolean
  onSelectStep: (idx: number) => void
  onReopenScreen: () => void
  onIntervene: (action: 'pause' | 'resume' | 'cancel' | 'confirm' | 'clarify' | 'steer', payload?: Record<string, unknown>) => Promise<void>
  onStartNewRun: (instruction: string) => void
}

export function MissionChatPane({
  children, runId, title, status, releaseVerdict = '', environment, clientTargets, steps, subGoals = [],
  findings = [], failureError = '', canCrystallize = false, hasFeedbackCandidates = true,
  provenance = null, selectedStepIdx, clarifications, summaryText, screenVisible,
  onSelectStep, onReopenScreen, onIntervene, onStartNewRun,
}: Props) {
  const [expanded, setExpanded] = useState(true)
  const { execute } = useProjectActions()
  const [input, setInput] = useState('')
  const meta = runStatus(status, releaseVerdict)
  const isActive = status === 'RUNNING' || status === 'QUEUED'
  const isPaused = status === 'PAUSED'
  const isGate = status === 'AWAITING_CONFIRM' || status === 'AWAITING_CLARIFICATION'
  const blockingQuestions = clarifications.filter((q) => q.blocking && !q.resolved)

  const handleSend = () => {
    const clean = input.trim()
    if (!clean) return
    setInput('')
    if (isGate && blockingQuestions[0]?.question_id === 'business_subject') {
      void onIntervene('clarify', { answers: { business_subject: clean } })
    } else if (isActive || isPaused) {
      void onIntervene('steer', { instruction: clean })
    } else {
      onStartNewRun(clean)
    }
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  return (
    <div className="flex h-full min-w-[300px] flex-1 flex-col">
      <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b px-5" style={{ borderColor: 'var(--lg-border-outer)' }}>
        <div className="flex min-w-0 items-center gap-2.5">
          <h2 className="truncate text-sm font-semibold">{title || runId}</h2>
          <span className="shrink-0 text-xs font-medium" style={{ color: meta.color }}>
            {meta.label}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5 text-xs">
          {execute && isActive && (
            <button type="button" onClick={() => void onIntervene('pause')} className="glass-sub inline-flex items-center gap-1 rounded-md px-2 py-1">
              <Pause className="size-3" aria-hidden="true" />
              <span>暂停</span>
            </button>
          )}
          {execute && isPaused && (
            <button type="button" onClick={() => void onIntervene('resume')} className="glass-sub inline-flex items-center gap-1 rounded-md px-2 py-1">
              <Play className="size-3" aria-hidden="true" />
              <span>继续</span>
            </button>
          )}
          {execute && (isActive || isPaused) && (
            <button type="button" onClick={() => void onIntervene('cancel')} className="glass-sub inline-flex items-center gap-1 rounded-md px-2 py-1" style={{ color: 'var(--lg-danger)' }}>
              <Square className="size-3" aria-hidden="true" />
              <span>终止</span>
            </button>
          )}
          {!screenVisible && (
            <button type="button" onClick={onReopenScreen} className="glass-sub inline-flex items-center gap-1.5 rounded-md px-2.5 py-1">
              <Monitor className="size-3.5" aria-hidden="true" />
              <span>打开屏幕</span>
            </button>
          )}
        </div>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-6">
        <div className="mx-auto max-w-xl space-y-6">
          <div className="glass-sub ml-auto w-fit max-w-[88%] rounded-2xl px-4 py-2.5 text-sm">
            {title}
          </div>

          <PlanProvenanceBar provenance={provenance} />

          {steps.length > 0 && (
            <div className="space-y-2">
              <button
                type="button"
                onClick={() => setExpanded((v) => !v)}
                className="lg-muted flex items-center gap-1.5 text-xs font-medium hover:opacity-100"
              >
                <span>已执行 {steps.length} 步</span>
                {expanded ? <ChevronUp className="size-3.5" aria-hidden="true" /> : <ChevronDown className="size-3.5" aria-hidden="true" />}
              </button>
              {expanded && (
                <div className="space-y-0.5">
                  {steps.map((step, idx) => {
                    const active = idx === selectedStepIdx
                    const counts = assertionCounts(step.assertions || [])
                    const failed = step.status === 'FAIL' || counts.failed > 0
                    const ok = step.status === 'PASS' && !failed && !counts.blocked && !counts.skipped
                    return (
                      <button
                        key={`${step.step_id}-${idx}`}
                        type="button"
                        onClick={() => onSelectStep(idx)}
                        className="flex w-full items-center justify-between gap-3 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors"
                        style={{ backgroundColor: active ? 'var(--lg-surface-strong)' : 'transparent', color: active ? 'var(--lg-text)' : 'var(--lg-muted)' }}
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <span className="w-3.5 shrink-0 text-center" style={{ color: ok ? 'var(--lg-success)' : failed ? 'var(--lg-danger)' : 'var(--lg-warning)' }}>
                            {ok ? <Check className="size-3.5" aria-hidden="true" /> : failed ? <X className="size-3.5" aria-hidden="true" /> : '•'}
                          </span>
                          <span className="truncate">{step.thought || step.step_id}</span>
                          <AssertionCounts counts={counts} />
                        </span>
                        <span className="lg-muted shrink-0 font-mono">{step.duration_ms ? `${(step.duration_ms / 1000).toFixed(1)}s` : ''}</span>
                      </button>
                    )
                  })}
                </div>
              )}
            </div>
          )}

          {children}
          {summaryText && <p className="text-sm leading-relaxed">{summaryText}</p>}

          {(status === 'FAILED' || status === 'CANCELLED') && failureError && (
            <div className="rounded-2xl p-3.5 text-xs" style={{ background: 'var(--lg-danger-soft)', color: 'var(--lg-danger)' }}>
              <span className="font-semibold">{status === 'FAILED' ? '执行异常终止：' : '任务已终止：'}</span>{failureError}
            </div>
          )}

          {findings.length > 0 && (
            <div className="space-y-2">
              <div className="text-xs font-semibold" style={{ color: 'var(--lg-danger)' }}>发现缺陷（{findings.length} 项已记入缺陷账本）</div>
              {findings.slice(0, 5).map((f, fi) => (
                <div key={String(f.fingerprint || fi)} className="glass-sub space-y-1 rounded-2xl p-3 text-xs">
                  <div className="font-semibold" style={{ color: 'var(--lg-danger)' }}>[{String(f.severity || 'P1')}] {String(f.title || f.summary || '')}</div>
                  <div className="lg-muted">{String(f.root_cause || f.reason || '')}</div>
                  {Boolean(f.fix_suggestion) && <div style={{ color: 'var(--lg-success)' }}>建议：{String(f.fix_suggestion)}</div>}
                </div>
              ))}
            </div>
          )}

          {execute && isGate && blockingQuestions.length > 0 && (
            <div className="glass-panel space-y-3 rounded-2xl p-4" style={{ borderColor: 'var(--lg-warning)' }}>
              {blockingQuestions.map((q) => (
                <div key={q.question_id} className="space-y-2.5">
                  <div className="text-sm font-medium">需要你确认后继续执行</div>
                  <p className="lg-muted text-xs">{q.prompt.replace(/`/g, '')}</p>
                  {subGoals.length > 0 && (
                    <div className="space-y-1 rounded-xl p-2.5 text-xs" style={{ background: 'var(--lg-surface-subtle)' }}>
                      {subGoals.slice(0, 4).map((g) => (
                        <div key={g.sub_goal_id} className="truncate font-mono">
                          [{g.risk_level || 'L0'}] {g.sub_goal_id} · {g.title}
                        </div>
                      ))}
                    </div>
                  )}
                  <div className="flex flex-wrap gap-2">
                    <BusinessClarification q={q} provenance={provenance}
                      send={opt => onIntervene('clarify', { answers: { [q.question_id]: opt } })} />
                    <button type="button" onClick={() => void onIntervene('cancel')} className="glass-sub rounded-lg px-3 py-1.5 text-xs font-medium" style={{ color: 'var(--lg-danger)' }}>
                      终止任务
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {execute && status === 'COMPLETED' && <RunCompletionBar key={runId} runId={runId} releaseVerdict={releaseVerdict} canCrystallize={canCrystallize} canExtractRules={hasFeedbackCandidates} />}
        </div>
      </div>

      {execute && <div className="shrink-0 px-5 pt-2 pb-4">
        <div className="glass-panel mx-auto max-w-xl rounded-2xl p-2.5">
          <textarea
            aria-label="继续追问或插话纠偏"
            rows={1}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={isActive || isPaused ? '输入插话纠偏指引…' : '继续追问或发起下一轮测试…'}
            className="w-full resize-none bg-transparent px-1.5 py-1 text-sm focus:outline-none"
          />
          <div className="mt-1 flex items-center justify-between px-1">
            <span className="lg-muted text-xs">
              {environment} · {clientTargets.join(', ') || 'PC'}
            </span>
            <button
              type="button"
              aria-label="发送指令"
              disabled={!input.trim()}
              onClick={handleSend}
              className="glass-btn-primary flex size-7 items-center justify-center rounded-full disabled:opacity-40"
            >
              <ArrowUp className="size-3.5" aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>}
    </div>
  )
}
