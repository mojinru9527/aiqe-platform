import { useState } from 'react'
import { BusinessFrames } from './BusinessFrames'
import { ArtifactImage } from './ArtifactImage'
import { ChevronLeft, ChevronRight, ShieldAlert, X } from 'lucide-react'
import { buildArtifactUrl, type UnifiedRunEvent, type UnifiedRunSnapshot, type UnifiedRunStepRecord } from '../apiRuns'
import { AgentLogsDrawer } from './AgentLogsDrawer'
import { CrossSystemDiffView } from './CrossSystemDiffView'

interface Props {
  runId: string
  snapshot?: UnifiedRunSnapshot | null
  status: string
  steps: UnifiedRunStepRecord[]
  selectedStepIdx: number
  events: UnifiedRunEvent[]
  connectionState: string
  onSelectStep: (idx: number) => void
  onClose: () => void
}

export function AgentScreenPane({
  runId,
  snapshot,
  status,
  steps,
  selectedStepIdx,
  events,
  connectionState,
  onSelectStep,
  onClose,
}: Props) {
  const [logsOpen, setLogsOpen] = useState(false)
  const total = steps.length
  const step = total > 0 ? steps[Math.min(selectedStepIdx, total - 1)] : null
  const isGate = status === 'AWAITING_CONFIRM' || status === 'AWAITING_CLARIFICATION'

  const frameEvent = [...events]
    .reverse()
    .find((e) => e.event_type === 'frame_updated' && (e.step_index === selectedStepIdx || e.step_index == null))
  const sandboxEvent = [...events]
    .reverse()
    .find((e) => e.event_type === 'sandbox_output' && (e.step_index === selectedStepIdx || e.step_index == null))

  const artifactId = String(step?.screenshot_path || frameEvent?.payload?.artifact_id || '')
  const screenshotUrl = artifactId && !artifactId.includes('/') ? buildArtifactUrl(runId, artifactId) : ''
  const sandboxStdout = String(sandboxEvent?.payload?.stdout || step?.observation?.stdout || '')
  const isCrossSystem = frameEvent?.payload?.kind === 'cross_system_reconciliation'
  const engineStr = String(frameEvent?.payload?.engine || '').toLowerCase()
  const isMobileFrame = Boolean(frameEvent?.payload?.is_mobile) || /android|ios|mobile/.test(engineStr)
  const stepAssertions = step?.assertions || []
  const failedAssertCnt = stepAssertions.filter((a) => a.passed === false).length
  const assertionsBlock = stepAssertions.length > 0 ? (
    <div className="glass-sub mx-auto mt-3 w-full max-w-2xl space-y-1.5 rounded-2xl p-4">
      <div className="flex items-center justify-between text-xs font-medium">
        <span className="lg-muted">结构化断言检查项（共 {stepAssertions.length} 项）</span>
        {failedAssertCnt > 0 && <span className="font-mono" style={{ color: 'var(--lg-danger)' }}>未通过 {failedAssertCnt} 项</span>}
      </div>
      {stepAssertions.map((a, i) => (
        <div key={i} className="flex items-start justify-between gap-2 text-xs">
          <span className="min-w-0 flex-1 break-words">{String(a.label || a.expected || `检查项 #${i + 1}`)}{a.actual !== undefined ? ` — ${String(a.actual)}` : ''}</span>
          <span className="shrink-0 font-mono font-semibold" style={{ color: a.passed ? 'var(--lg-success)' : 'var(--lg-danger)' }}>{a.passed ? 'PASS' : a.status === 'BLOCKED' ? '缺证' : 'FAIL'}</span>
        </div>
      ))}
    </div>
  ) : null

  return (
    <aside
      aria-label="Agent 实时执行屏幕"
      className="flex h-[52%] min-h-[300px] w-full shrink-0 flex-col border-t xl:h-full xl:w-[52%] xl:min-w-[380px] xl:max-w-[840px] xl:border-t-0 xl:border-l"
      style={{ background: 'var(--lg-surface)', borderColor: 'var(--lg-border-outer)' }}
    >
      <div className="flex h-12 shrink-0 items-center justify-between gap-3 border-b px-4" style={{ borderColor: 'var(--lg-border-outer)' }}>
        <div className="flex min-w-0 items-center gap-2">
          <span className="lg-muted shrink-0 font-mono text-xs">
            {total > 0 ? `${Math.min(selectedStepIdx + 1, total)}/${total}` : '0/0'}
          </span>
          <span className="truncate text-sm font-medium">
            {step ? step.thought || step.step_id : isGate ? '等待人工确认' : '实时执行画布'}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            onClick={() => setLogsOpen((v) => !v)}
            className="glass-sub rounded-lg px-2.5 py-1 text-xs font-medium"
            style={{ color: logsOpen ? 'var(--lg-accent)' : 'var(--lg-muted)' }}
          >
            {logsOpen ? '收起日志' : '抓包与日志'}
          </button>
          <button type="button" onClick={onClose} aria-label="关闭右侧屏幕" title="关闭右侧屏幕" className="flex size-7 items-center justify-center rounded-lg" style={{ color: 'var(--lg-muted)' }}>
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-5">
        {isGate && !step ? (
          <div className="mx-auto flex h-full max-w-md flex-col items-center justify-center gap-3 text-center">
            <ShieldAlert className="size-8" style={{ color: 'var(--lg-warning)' }} aria-hidden="true" />
            <div className="text-base font-semibold">已安全暂停，等待你的决策</div>
            <p className="lg-muted text-xs leading-relaxed">请在左侧确认卡片中选择处理方式后，Agent 将从当前断点继续执行。</p>
          </div>
        ) : isCrossSystem ? (
          <CrossSystemDiffView
            title={String(frameEvent?.payload?.title || step?.thought || '')}
            outcome={String(frameEvent?.payload?.outcome || step?.status || '')}
            reason={String(frameEvent?.payload?.reason || step?.observation?.reason || '')}
            rows={Array.isArray(frameEvent?.payload?.rows) ? (frameEvent.payload.rows as Array<Record<string, unknown>>) : []}
          />
        ) : snapshot?.run_id === runId && step?.action?.mode === 'business_check' && snapshot.artifacts?.some(a => a.kind === 'screenshot' && a.mime_type === 'image/png') ? (
          <BusinessFrames snapshot={snapshot} step={step} />
        ) : screenshotUrl ? (
          <div className="mx-auto flex max-w-3xl flex-col items-center gap-3">
            {isMobileFrame ? (
              <div className="w-full max-w-[260px] rounded-[28px] border-4 p-2 shadow-lg" style={{ borderColor: 'var(--lg-text)', background: 'var(--lg-surface-strong)' }}>
                <div className="mx-auto mb-2 h-1 w-12 rounded-full opacity-30" style={{ background: 'var(--lg-text)' }} />
                <ArtifactImage src={screenshotUrl} alt={step?.thought || '真机截图'} className="block w-full rounded-[18px] object-contain" />
              </div>
            ) : (
              <div className="w-full overflow-hidden rounded-2xl border" style={{ borderColor: 'var(--lg-border-outer)' }}>
                <ArtifactImage src={screenshotUrl} alt={step?.thought || '执行截图'} className="block w-full object-contain" />
              </div>
            )}
            <div className="lg-muted flex w-full items-center justify-between text-xs">
              <span>{isMobileFrame ? `${engineStr || 'mobile'} 真机画面` : String(step?.observation?.reason || step?.status || '')}</span>
              <span className="font-mono">{step?.duration_ms ? `${step.duration_ms}ms` : ''}</span>
            </div>
            {assertionsBlock}
          </div>
        ) : sandboxStdout ? (
          <div className="mx-auto max-w-2xl space-y-3">
            <div className="lg-muted text-xs font-medium">Code-Act 沙盒输出</div>
            <pre className="overflow-x-auto rounded-2xl border p-4 font-mono text-xs leading-relaxed" style={{ background: 'var(--lg-code-bg)', borderColor: 'var(--lg-border-outer)' }}>
              {sandboxStdout}
            </pre>
            {assertionsBlock}
          </div>
        ) : step ? (
          <div className="mx-auto max-w-2xl space-y-4">
            <div className="glass-sub space-y-3 rounded-2xl p-5">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="font-mono font-semibold">{step.step_id}</span>
                <span className="font-medium" style={{ color: step.status === 'PASS' ? 'var(--lg-success)' : step.status === 'FAIL' ? 'var(--lg-danger)' : 'var(--lg-warning)' }}>
                  {step.status}
                </span>
              </div>
              <p className="text-sm font-medium">{step.thought || '步骤已执行'}</p>
              <p className="lg-muted text-xs leading-relaxed">
                {step.observation?.reason
                  ? String(step.observation.reason)
                  : step.status === 'BLOCKED'
                    ? '本步骤被环境前置条件、依赖输出或测试账号租约阻塞，暂未产出截图。'
                    : step.status === 'FAIL'
                      ? '本步骤校验未通过，请展开下方断言与抓包日志查看详情。'
                      : '本步骤为接口/规则检查，未产生浏览器截图。'}
              </p>
              {assertionsBlock}
              {(step.status === 'BLOCKED' || step.status === 'FAIL' || !(step.assertions || []).length) && (() => {
                const allLogs = events.filter((e) => ['thought', 'console_event'].includes(e.event_type))
                const scopedLogs = allLogs.filter(
                  (e) => e.step_index === selectedStepIdx || (Boolean(step.step_id) && e.payload?.sub_goal_id === step.step_id),
                )
                const recentLogs = (scopedLogs.length > 0 ? scopedLogs : allLogs.filter((e) => e.step_index == null && !e.payload?.sub_goal_id)).slice(-4)
                return (
                  <div className="space-y-2 border-t pt-3" style={{ borderColor: 'var(--lg-border-outer)' }}>
                    {recentLogs.length > 0 && (
                      <div className="space-y-1 rounded-xl p-2.5 font-mono text-[11px]" style={{ background: 'var(--lg-code-bg)' }}>
                        {recentLogs.map((ev) => (
                          <div key={ev.seq} className="truncate">
                            [{ev.event_type}] {String(ev.payload.thought || ev.payload.message || JSON.stringify(ev.payload))}
                          </div>
                        ))}
                      </div>
                    )}
                    <button type="button" onClick={() => setLogsOpen(true)} className="text-xs font-medium hover:underline" style={{ color: 'var(--lg-accent)' }}>
                      展开完整抓包与日志
                    </button>
                  </div>
                )
              })()}
            </div>
          </div>
        ) : (
          <div className="lg-muted flex h-full items-center justify-center text-sm">
            等待 Agent 产生第一帧画面或执行结果…
          </div>
        )}
      </div>

      {logsOpen && <AgentLogsDrawer step={step} selectedStepIdx={selectedStepIdx} events={events} onClose={() => setLogsOpen(false)} />}

      <div className="flex h-11 shrink-0 items-center justify-between border-t px-4 text-xs" style={{ borderColor: 'var(--lg-border-outer)' }}>
        <div className="flex items-center gap-1.5">
          <button type="button" disabled={selectedStepIdx <= 0} onClick={() => onSelectStep(Math.max(0, selectedStepIdx - 1))} className="flex items-center gap-0.5 rounded px-1.5 py-1 disabled:opacity-40" style={{ color: 'var(--lg-muted)' }}>
            <ChevronLeft className="size-3.5" aria-hidden="true" />
            <span>上一步</span>
          </button>
          <div className="flex items-center gap-1">
            {steps.slice(0, 8).map((st, idx) => (
              <button
                key={`${st.step_id}-dot-${idx}`}
                type="button"
                onClick={() => onSelectStep(idx)}
                className="flex size-6 items-center justify-center rounded-md font-mono text-xs"
                style={{
                  backgroundColor: idx === selectedStepIdx ? 'var(--lg-accent)' : 'transparent',
                  color: idx === selectedStepIdx ? 'var(--lg-on-accent)' : 'var(--lg-muted)',
                }}
              >
                {idx + 1}
              </button>
            ))}
          </div>
          <button type="button" disabled={selectedStepIdx >= total - 1} onClick={() => onSelectStep(Math.min(total - 1, selectedStepIdx + 1))} className="flex items-center gap-0.5 rounded px-1.5 py-1 disabled:opacity-40" style={{ color: 'var(--lg-muted)' }}>
            <span>下一步</span>
            <ChevronRight className="size-3.5" aria-hidden="true" />
          </button>
        </div>
        <span className="lg-muted font-mono">
          {connectionState === 'live' ? '实时流' : connectionState === 'reconnecting' ? '重连中…' : connectionState === 'error' ? '轮询同步中' : step?.duration_ms ? `${(step.duration_ms / 1000).toFixed(1)}s` : ''}
        </span>
      </div>
    </aside>
  )
}
