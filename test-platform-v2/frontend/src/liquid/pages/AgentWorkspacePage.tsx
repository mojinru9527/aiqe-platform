import { useProjectActions } from '../projectAccess'
import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { useAuthStore } from '@/stores/auth'
import {
  createUnifiedRun,
  getUnifiedRun,
  interveneUnifiedRun,
  type UnifiedRunStepRecord,
} from '../apiRuns'
import { AgentScreenPane } from '../components/AgentScreenPane'
import { BusinessReport } from '../components/BusinessReport'
import { EmptyMissionPrompt } from '../components/EmptyMissionPrompt'
import { MissionChatPane } from '../components/MissionChatPane'
import { useLiquidStore } from '../store'
import { TERMINAL_EVENTS, useRunStream } from '../useRunStream'
import { deriveLiveStatus, TERMINAL_STATUSES } from '../runStatus'

export default function AgentWorkspacePage() {
  const { execute } = useProjectActions()
  const queryClient = useQueryClient()
  const project = useAuthStore(s => s.currentProjectId)
  const user = useAuthStore(s => s.user?.id)
  const { activePackSlug, activeEnvName, activeVersionId, activeRunId, setActiveRunId } = useLiquidStore()
  const [submitting, setSubmitting] = useState(false)
  const [selectedStepIdx, setSelectedStepIdx] = useState(0)
  const [screenVisible, setScreenVisible] = useState(true)
  const [pollFallback, setPollFallback] = useState(false)

  const { data: snapshot, isError: snapshotError } = useQuery({
    queryKey: ['liquid-unified-run', activeRunId, project],
    queryFn: () => getUnifiedRun(activeRunId),
    enabled: Boolean(activeRunId),
    refetchInterval: pollFallback ? 3000 : false,
    retry: false,
  })

  useEffect(() => {
    if (snapshotError && activeRunId) setActiveRunId('')
  }, [snapshotError, activeRunId, setActiveRunId])

  const snapshotStatus = String(snapshot?.status || 'QUEUED')
  const isSnapshotTerminal = TERMINAL_STATUSES.has(snapshotStatus)

  const { events, connectionState } = useRunStream(
    activeRunId,
    Boolean(activeRunId && !isSnapshotTerminal),
    snapshot?.events,
    (ev) => {
      if (TERMINAL_EVENTS.has(ev.event_type)) {
        void queryClient.invalidateQueries({ queryKey: ['liquid-unified-run', activeRunId] })
        void queryClient.invalidateQueries({ queryKey: ['liquid-unified-runs'] })
      }
    },
  )

  const status = useMemo(() => deriveLiveStatus(snapshotStatus, events), [snapshotStatus, events])

  useEffect(() => {
    setPollFallback(Boolean(activeRunId && !isSnapshotTerminal && connectionState !== 'live'))
  }, [activeRunId, isSnapshotTerminal, connectionState])

  const mergedSteps = useMemo<UnifiedRunStepRecord[]>(() => {
    const persisted = snapshot?.steps || []
    if (persisted.length > 0) return persisted
    const derived: UnifiedRunStepRecord[] = []
    for (const ev of events) {
      if (ev.event_type === 'step_finished') {
        const rawAssertions = ev.payload.assertions
        derived.push({
          step_index: typeof ev.step_index === 'number' ? ev.step_index : derived.length,
          step_id: String(ev.payload.sub_goal_id || `SG-${derived.length + 1}`),
          status: String(ev.payload.outcome || 'PASS'),
          thought: String(ev.payload.title || ''),
          observation: { reason: String(ev.payload.reason || '') },
          assertions: Array.isArray(rawAssertions) ? (rawAssertions as UnifiedRunStepRecord['assertions']) : [],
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
  }): Promise<boolean> => {
    if (!execute) return false
    if (!activePackSlug) {
      toast.error('请先在左侧选择或导入项目配置包')
      return false
    }
    setSubmitting(true)
    try {
      const created = await createUnifiedRun({
        pack_slug: activePackSlug,
        instruction: payload.instruction,
        environment: payload.environment || activeEnvName || 'test',
        client_targets: payload.client_targets || ['desktop_chromium'],
        attachments: payload.attachments,
        parent_run_id: activeRunId || undefined,
        version_id: activeVersionId || undefined,
      })
      const now = useLiquidStore.getState()
      const auth = useAuthStore.getState()
      if (auth.user?.id !== user || auth.currentProjectId !== project || now.activePackSlug !== activePackSlug
        || now.activeVersionId !== activeVersionId || now.activeEnvName !== activeEnvName || now.activeRunId !== activeRunId) {
        return false
      }
      setActiveRunId(created.run_id)
      setSelectedStepIdx(0)
      setScreenVisible(true)
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-runs'] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-run', created.run_id] })
      return true
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发起测试任务失败')
      return false
    } finally {
      setSubmitting(false)
    }
  }

  const handleIntervene = async (
    action: 'pause' | 'resume' | 'cancel' | 'confirm' | 'clarify' | 'steer',
    payload?: Record<string, unknown>,
  ) => {
    if (!activeRunId || !execute) return
    try {
      await interveneUnifiedRun(activeRunId, { action, payload })
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-run', activeRunId] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-unified-runs'] })
      if (action === 'steer') toast.success('已向 Agent 发送纠偏指引')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '干预操作失败')
    }
  }

  const releaseVerdict = String(snapshot?.report?.release_verdict || '')
  const findings = snapshot?.report?.findings || []
  const canCrystallize = useMemo(
    () => releaseVerdict === 'GO' && snapshot?.can_crystallize === true,
    [releaseVerdict, snapshot?.can_crystallize],
  )
  const failureError = useMemo(() => {
    const failEv = [...events].reverse().find((e) => e.event_type === 'run_failed' || e.event_type === 'run_cancelled')
    return String(failEv?.payload?.error || failEv?.payload?.reason || snapshot?.session?.failure_reason || '')
  }, [events, snapshot?.session?.failure_reason])

  const hasFeedbackCandidates = useMemo(
    () =>
      Boolean(
        (snapshot?.report?.findings?.length || 0) > 0 ||
          mergedSteps.some((s) => s.status === 'PASS' || s.status === 'FAIL'),
      ),
    [snapshot?.report?.findings, mergedSteps],
  )

  const planProvenance = useMemo(() => {
    const fromSnap = snapshot?.session?.planning_provenance as Record<string, unknown> | undefined
    if (fromSnap && typeof fromSnap === 'object') return fromSnap
    const ev = events.find((e) => e.event_type === 'plan_ready' || e.event_type === 'run_started')
    const p = ev?.payload?.planning_provenance
    return p && typeof p === 'object' ? (p as Record<string, unknown>) : null
  }, [snapshot?.session?.planning_provenance, events])

  if (!activeRunId && !execute) {
    return <section className="mx-auto max-w-xl space-y-3 px-6 py-16">
      <h1 className="text-lg font-semibold">查看项目测试</h1>
      <p className="lg-muted text-sm">当前项目没有执行权限。你可以从侧栏选择最近的测试任务查看证据，或打开项目知识库了解检查规则。</p>
    </section>
  }

  if (!activeRunId) {
    return (
      <EmptyMissionPrompt
        key={[project, activePackSlug].join('/')}
        submitting={submitting}
        onSubmit={(payload) => handleStartRun(payload)}
      />
    )
  }

  return (
    <div className="flex h-full w-full flex-col overflow-y-auto xl:flex-row xl:overflow-hidden">
      <MissionChatPane
        runId={activeRunId}
        title={String(snapshot?.session?.instruction || activeRunId)}
        status={status}
        releaseVerdict={releaseVerdict}
        environment={snapshot?.environment || activeEnvName || 'test'}
        clientTargets={snapshot?.session?.client_targets || ['desktop_chromium']}
        steps={mergedSteps}
        subGoals={snapshot?.session?.sub_goals || []}
        findings={findings}
        failureError={failureError}
        canCrystallize={canCrystallize}
        hasFeedbackCandidates={hasFeedbackCandidates && planProvenance?.mode !== 'BUSINESS_CHECK'}
        provenance={planProvenance}
        selectedStepIdx={selectedStepIdx}
        clarifications={snapshot?.session?.clarifications || []}
        summaryText={
          snapshot?.report?.summary
            ? `本轮结论：${releaseVerdict || '已完成'}（通过 ${snapshot.report.summary.passed ?? 0} · 失败 ${snapshot.report.summary.failed ?? 0} · 阻塞 ${snapshot.report.summary.blocked ?? 0}）。点击步骤可在右侧查看证据与断言明细。`
            : ''
        }
        screenVisible={screenVisible}
        onSelectStep={(idx) => {
          setSelectedStepIdx(idx)
          setScreenVisible(true)
        }}
        onReopenScreen={() => setScreenVisible(true)}
        onIntervene={handleIntervene}
        onStartNewRun={(instruction) => void handleStartRun({ instruction })}
      >
        {snapshot && <BusinessReport key={"report-" + activeRunId} snapshot={snapshot} />}
      </MissionChatPane>
      {screenVisible && (
        <AgentScreenPane
          snapshot={snapshot}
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
