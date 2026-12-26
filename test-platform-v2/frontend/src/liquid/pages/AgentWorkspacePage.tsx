import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import {
  createUnifiedRun,
  getUnifiedRun,
  interveneUnifiedRun,
  type UnifiedRunStepRecord,
} from '../apiRuns'
import { AgentScreenPane } from '../components/AgentScreenPane'
import { EmptyMissionPrompt } from '../components/EmptyMissionPrompt'
import { MissionChatPane } from '../components/MissionChatPane'
import { useLiquidStore } from '../store'
import { TERMINAL_EVENTS, useRunStream } from '../useRunStream'

const TERMINAL_STATUSES = new Set(['COMPLETED', 'FAILED', 'CANCELLED'])

export default function AgentWorkspacePage() {
  const queryClient = useQueryClient()
  const { activePackSlug, activeEnvName, activeVersionId, activeRunId, setActiveRunId } = useLiquidStore()
  const [submitting, setSubmitting] = useState(false)
  const [selectedStepIdx, setSelectedStepIdx] = useState(0)
  const [screenVisible, setScreenVisible] = useState(true)

  const { data: snapshot } = useQuery({
    queryKey: ['liquid-unified-run', activeRunId],
    queryFn: () => getUnifiedRun(activeRunId),
    enabled: Boolean(activeRunId),
    retry: false,
  })

  const status = String(snapshot?.status || 'QUEUED')
  const isTerminal = TERMINAL_STATUSES.has(status)

  const { events, connectionState } = useRunStream(
    activeRunId,
    Boolean(activeRunId && !isTerminal),
    snapshot?.events,
    (ev) => {
      if (TERMINAL_EVENTS.has(ev.event_type)) {
        void queryClient.invalidateQueries({ queryKey: ['liquid-unified-run', activeRunId] })
        void queryClient.invalidateQueries({ queryKey: ['liquid-unified-runs'] })
      }
    },
  )

  const mergedSteps = useMemo<UnifiedRunStepRecord[]>(() => {
    const persisted = snapshot?.steps || []
    if (persisted.length > 0) return persisted
    const derived: UnifiedRunStepRecord[] = []
    for (const ev of events) {
      if (ev.event_type === 'step_finished') {
        derived.push({
          step_index: typeof ev.step_index === 'number' ? ev.step_index : derived.length,
          step_id: String(ev.payload.sub_goal_id || `SG-${derived.length + 1}`),
          status: String(ev.payload.outcome || 'PASS'),
          thought: String(ev.payload.title || ''),
          observation: { reason: String(ev.payload.reason || '') },
          screenshot_path: String(ev.payload.screenshot_ref || ''),
          duration_ms: Number(ev.payload.duration_ms || 0),
        })
      }
    }
    return derived
  }, [snapshot?.steps, events])

  useEffect(() => {
    if (mergedSteps.length > 0 && selectedStepIdx >= mergedSteps.length) {
      setSelectedStepIdx(mergedSteps.length - 1)
    }
  }, [mergedSteps.length, selectedStepIdx])

  const handleStartRun = async (payload: {
    instruction: string
    environment?: string
    client_targets?: string[]
    attachments?: Array<Record<string, unknown>>
  }) => {
    if (!activePackSlug) {
      toast.error('请先在左侧选择或导入项目配置包')
      return
    }
    setSubmitting(true)
    try {
      const created = await createUnifiedRun({
        pack_slug: activePackSlug,
        instruction: payload.instruction,
        environment: payload.environment || activeEnvName || 'test',
        client_targets: payload.client_targets || ['desktop_chromium'],
        attachments: payload.attachments,
        version_id: activeVersionId || undefined,
      })
      setActiveRunId(created.run_id)
      setSelectedStepIdx(0)
      setScreenVisible(true)
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-runs'] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-run', created.run_id] })
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发起测试任务失败')
    } finally {
      setSubmitting(false)
    }
  }

  const handleIntervene = async (
    action: 'pause' | 'resume' | 'cancel' | 'confirm' | 'clarify' | 'steer',
    payload?: Record<string, unknown>,
  ) => {
    if (!activeRunId) return
    try {
      await interveneUnifiedRun(activeRunId, { action, payload })
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-run', activeRunId] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-runs'] })
      if (action === 'steer') toast.success('已向 Agent 发送纠偏指引')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '干预操作失败')
    }
  }

  const summaryText = useMemo(() => {
    const summary = snapshot?.report?.summary
    if (!summary) return ''
    const verdict = snapshot?.report?.release_verdict || ''
    return `本轮结论：${verdict || '已完成'}（通过 ${summary.passed ?? 0} · 失败 ${summary.failed ?? 0} · 阻塞 ${summary.blocked ?? 0}）。点击上方步骤可在右侧大屏查看对应画面与证据。`
  }, [snapshot?.report])

  if (!activeRunId) {
    return (
      <EmptyMissionPrompt
        submitting={submitting}
        onSubmit={(payload) => void handleStartRun(payload)}
      />
    )
  }

  return (
    <div className="flex h-full w-full overflow-hidden">
      <MissionChatPane
        runId={activeRunId}
        title={String(snapshot?.session?.instruction || activeRunId)}
        status={status}
        environment={snapshot?.environment || activeEnvName || 'test'}
        clientTargets={snapshot?.session?.client_targets || ['desktop_chromium']}
        steps={mergedSteps}
        selectedStepIdx={selectedStepIdx}
        clarifications={snapshot?.session?.clarifications || []}
        summaryText={summaryText}
        screenVisible={screenVisible}
        onSelectStep={(idx) => {
          setSelectedStepIdx(idx)
          setScreenVisible(true)
        }}
        onReopenScreen={() => setScreenVisible(true)}
        onIntervene={handleIntervene}
        onStartNewRun={(instruction) => void handleStartRun({ instruction })}
      />
      {screenVisible && (
        <AgentScreenPane
          runId={activeRunId}
          status={status}
          steps={mergedSteps}
          selectedStepIdx={selectedStepIdx}
          events={events}
          connectionState={connectionState}
          onSelectStep={setSelectedStepIdx}
          onClose={() => setScreenVisible(false)}
        />
      )}
    </div>
  )
}
