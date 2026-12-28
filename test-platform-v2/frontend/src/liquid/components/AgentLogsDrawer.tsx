import { useState } from 'react'
import type { UnifiedRunEvent, UnifiedRunStepRecord } from '../apiRuns'

type LogTab = 'assert' | 'network' | 'console'

interface Props {
  step: UnifiedRunStepRecord | null
  selectedStepIdx: number
  events: UnifiedRunEvent[]
  onClose: () => void
}

export function AgentLogsDrawer({ step, selectedStepIdx, events, onClose }: Props) {
  const [logTab, setLogTab] = useState<LogTab>('assert')
  const hasScopedMeta = events.some((e) => e.step_index != null || Boolean(e.payload?.sub_goal_id))
  const scopedEvents = hasScopedMeta
    ? events.filter((e) => e.step_index === selectedStepIdx || (Boolean(step?.step_id) && e.payload?.sub_goal_id === step?.step_id))
    : events
  const networkEvents = scopedEvents.filter((e) => e.event_type === 'network_captured')
  const consoleEvents = scopedEvents.filter((e) =>
    ['console_event', 'vlm_verdict', 'thought', 'sandbox_output'].includes(e.event_type),
  )

  return (
    <div
      className="flex h-[200px] shrink-0 flex-col border-t"
      style={{ borderColor: 'var(--lg-border-outer)', background: 'var(--lg-surface-strong)' }}
    >
      <div
        className="flex h-9 shrink-0 items-center justify-between border-b px-4 text-xs"
        style={{ borderColor: 'var(--lg-border-outer)' }}
      >
        <div className="flex items-center gap-4">
          {([
            ['assert', '断言'],
            ['network', `Network (${networkEvents.length})`],
            ['console', 'Console / 日志'],
          ] as Array<[LogTab, string]>).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setLogTab(id)}
              className="border-b-2 py-2 font-medium transition-colors"
              style={{
                borderColor: logTab === id ? 'var(--lg-accent)' : 'transparent',
                color: logTab === id ? 'var(--lg-text)' : 'var(--lg-muted)',
              }}
            >
              {label}
            </button>
          ))}
        </div>
        <button type="button" onClick={onClose} className="lg-muted text-xs">
          收起
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3 text-xs">
        {logTab === 'assert' && (
          <div className="space-y-1.5">
            {(step?.assertions || []).length === 0 ? (
              <div className="lg-muted">当前步骤暂无结构化断言记录。</div>
            ) : (
              (step?.assertions || []).map((a, i) => (
                <div key={i} className="flex items-center justify-between gap-2">
                  <span>{String(a.label || a.expected || `断言 #${i + 1}`)}</span>
                  <span className="font-mono" style={{ color: a.passed ? 'var(--lg-success)' : 'var(--lg-danger)' }}>
                    {a.passed ? 'PASS' : 'FAIL'}
                  </span>
                </div>
              ))
            )}
          </div>
        )}
        {logTab === 'network' && (
          <div className="space-y-1 font-mono">
            {networkEvents.length === 0 ? (
              <div className="lg-muted font-sans">暂无浏览器抓包记录（纯接口/规则套件探针详情请查看「断言」或「Console / 日志」）。</div>
            ) : (
              networkEvents.map((ev) => (
                <div key={ev.seq} className="truncate">
                  {String(ev.payload.method || 'GET')} {String(ev.payload.status || '')} {String(ev.payload.url || '')}{' '}
                  ({String(ev.payload.duration_ms || 0)}ms)
                </div>
              ))
            )}
          </div>
        )}
        {logTab === 'console' && (
          <div className="space-y-1 font-mono">
            {consoleEvents.length === 0 ? (
              <div className="lg-muted font-sans">暂无 Console 或推理日志。</div>
            ) : (
              consoleEvents.slice(-20).map((ev) => (
                <div key={ev.seq} className="break-all">
                  [{ev.event_type}] {String(ev.payload.thought || ev.payload.stdout || JSON.stringify(ev.payload))}
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </div>
  )
}
