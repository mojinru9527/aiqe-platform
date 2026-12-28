import { useProjectActions } from '../projectAccess'
import { useState } from 'react'
import { Activity, Pause, Play, Square, Terminal } from 'lucide-react'
import { toast } from 'sonner'
import { cancelOrchestrateSession, type RunTraceStepItem } from '../api'
import { createUnifiedRun, interveneUnifiedRun } from '../apiRuns'
import { useOpenCreatedRun } from '../useOpenCreatedRun'
import { BusinessPreview } from './BusinessReport'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { SandboxProbeModal } from './SandboxProbeModal'
import { ScreenshotFilmstrip } from './ScreenshotFilmstrip'
import { useLiquidStore } from '../store'

interface Props {
  versionId: string
  sessions: Array<Record<string, unknown>>
  activeSessionId: string
  traces: RunTraceStepItem[]
  selectedStepId: string
  livePolling?: boolean
  onToggleLivePolling?: () => void
  onSelectSession: (sessionId: string) => void
  onSelectStep: (step: RunTraceStepItem) => void
  onSessionUpdated: (sessionId: string) => void
}

const STEP_TONE: Record<string, 'success' | 'danger' | 'warning' | 'neutral'> = {
  PASS: 'success',
  FAIL: 'danger',
  BLOCKED: 'warning',
  SKIPPED: 'neutral',
}

export function WhiteboxTracePanel({
  versionId,
  sessions,
  activeSessionId,
  traces,
  selectedStepId,
  livePolling = false,
  onToggleLivePolling,
  onSelectSession,
  onSelectStep,
  onSessionUpdated,
}: Props) {
  const { execute } = useProjectActions()
  const openCreatedRun = useOpenCreatedRun()
  const { activePackSlug, activeEnvName } = useLiquidStore()
  const [instruction, setInstruction] = useState('只读验证本版本核心主链路、安全响应头与首屏图片加载')
  const [clients, setClients] = useState<string[]>(['desktop_chromium'])
  const [running, setRunning] = useState(false)
  const selected = sessions.find((s) => s.session_id === activeSessionId)
  const canCancel = !running && ['EXECUTE', 'RUNNING', 'QUEUED', 'PAUSED', 'AWAITING_CONFIRM',
    'AWAITING_CLARIFICATION'].includes(String(selected?.state))
  const [cancelling, setCancelling] = useState(false)
  const [probeOpen, setProbeOpen] = useState(false)

  const toggleClient = (c: string) => {
    setClients((prev) => (prev.includes(c) ? prev.filter((x) => x !== c) : [...prev, c]))
  }

  const handleCancel = async () => {
    if (!activeSessionId || !canCancel) return
    setCancelling(true)
    try {
      if (selected?.mode === 'unified_run') await interveneUnifiedRun(activeSessionId, { action: 'cancel' })
      else await cancelOrchestrateSession(activeSessionId, '用户在白盒控制台手动终止执行')
      toast.success(`会话 ${activeSessionId} 已标记终止`)
      onSessionUpdated(activeSessionId)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '终止会话失败')
    } finally {
      setCancelling(false)
    }
  }

  const request = {
    pack_slug: activePackSlug,
    instruction: instruction.trim(),
    environment: activeEnvName || 'test',
    client_targets: clients.length ? clients : ['desktop_chromium'],
    version_id: versionId || undefined,
  }

  const handlePlanAndRun = async () => {
    if (!request.instruction || !request.pack_slug || running || !execute) return
    setRunning(true)
    try {
      const run = await createUnifiedRun(request)
      onSessionUpdated(run.run_id)
      openCreatedRun(run.run_id)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '执行测试会话失败')
    } finally {
      setRunning(false)
    }
  }

  const screenshotSteps = traces.filter((t) => Boolean(t.screenshot_path))

  return (
    <GlassPanel className="space-y-4 p-5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
          <h2 className="text-sm font-bold">自然语言编排 & 实时白盒执行轨迹时间轴</h2>
        </div>
        <select
          aria-label="切换持久化执行会话"
          value={activeSessionId}
          onChange={(e) => onSelectSession(e.target.value)}
          className="glass-pill rounded-full px-3 py-1 text-xs font-medium"
        >
          {sessions.length === 0 ? (
            <option value="">暂无历史会话</option>
          ) : (
            sessions.map((s) => {
              const sid = String(s.session_id || '')
              return (
                <option key={sid} value={sid}>
                  {sid} ({String(s.state || 'REPORT')})
                </option>
              )
            })
          )}
        </select>
      </div>

      {execute && <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2 lg-muted">
          <span>测试终端：</span>
          {[
            { id: 'desktop_chromium', label: 'PC Chromium' },
            { id: 'mobile_h5', label: 'Mobile H5' },
            { id: 'android_native', label: 'Android' },
          ].map((c) => (
            <label key={c.id} className="inline-flex cursor-pointer items-center gap-1">
              <input type="checkbox" checked={clients.includes(c.id)} onChange={() => toggleClient(c.id)} />
              <span>{c.label}</span>
            </label>
          ))}
        </div>
        <textarea
          aria-label="自然语言测试指令"
          rows={2}
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          className="glass-sub w-full rounded-2xl px-3.5 py-2.5 text-sm focus:outline-none"
        />
        <BusinessPreview body={request} />
        <div className="flex flex-wrap items-center justify-end gap-2">
          {onToggleLivePolling && (
            <GlassButton size="sm" onClick={onToggleLivePolling}>
              <Pause className="size-3.5" aria-hidden="true" />
              <span>{livePolling ? '暂停实时轮询' : '开启实时轮询'}</span>
            </GlassButton>
          )}
          <GlassButton size="sm" onClick={() => setProbeOpen(true)}>
            <Terminal className="size-3.5" aria-hidden="true" />
            <span>Code-Act 沙盒探针</span>
          </GlassButton>
          {activeSessionId && (
            <GlassButton variant="danger" size="sm" disabled={cancelling || !canCancel} title={!canCancel ? '当前无正在执行的会话' : '终止执行'} onClick={() => void handleCancel()}>
              <Square className="size-3" aria-hidden="true" />
              <span>{cancelling ? '终止中…' : '终止执行'}</span>
            </GlassButton>
          )}
          <GlassButton variant="primary" size="sm" disabled={running || !request.instruction || !request.pack_slug} onClick={() => void handlePlanAndRun()}>
            <Play className="size-3.5" aria-hidden="true" />
            <span>{running ? '创建中…' : '在工作台执行测试'}</span>
          </GlassButton>
        </div>
      </div>}

      <ScreenshotFilmstrip sessionId={activeSessionId} steps={screenshotSteps} onSelectStep={onSelectStep} />

      <div className="space-y-2">
        {traces.length === 0 ? (
          <div className="glass-sub rounded-2xl p-4 text-center lg-muted">
            尚无白盒轨迹记录。执行上方自然语言探测后，Thought → Action → Observation 步骤将自动持久化并在此回放。
          </div>
        ) : (
          traces.map((step) => {
            const active = selectedStepId === step.id
            return (
              <button
                key={step.id}
                type="button"
                onClick={() => onSelectStep(step)}
                className="glass-sub block w-full space-y-1.5 rounded-2xl p-3 text-left transition-colors"
                style={{ borderColor: active ? 'var(--lg-accent)' : 'var(--lg-border-outer)' }}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 font-semibold">
                    <span className="font-mono">#{step.step_index + 1} {step.step_id}</span>
                    <GlassBadge tone={STEP_TONE[step.status] || 'neutral'}>{step.status}</GlassBadge>
                  </div>
                  <span className="lg-muted font-mono">{step.duration_ms}ms</span>
                </div>
                <div className="lg-muted">Thought: {step.thought || '无'}</div>
                <div className="overflow-x-auto break-all rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-code-bg)' }}>
                  Action: {JSON.stringify(step.action)} · Observation: {JSON.stringify(step.observation)}
                </div>
              </button>
            )
          })
        )}
      </div>
      <SandboxProbeModal
        open={execute && probeOpen}
        sessionId={activeSessionId}
        versionId={versionId}
        onClose={() => setProbeOpen(false)}
        onCompleted={(sid) => {
          const target = sid || activeSessionId
          if (target) onSessionUpdated(target)
        }}
      />
    </GlassPanel>
  )
}
