import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchEnvironments } from '@/api/environment'
import { useAuthStore } from '@/stores/auth'
import {
  getLatestEvalRevision,
  getOrchestrateReleaseDecision,
  getOrchestrateReproPack,
  getOrchestrateTrace,
  getVersionReadiness,
  listOrchestrateSessions,
  listReleaseVersions,
  type EvalSuiteRevisionData,
  type ReleaseVersionItem,
  type RunTraceStepItem,
} from '../api'
import { AcceptanceReportModal } from '../components/AcceptanceReportModal'
import { EvalSuitePanel } from '../components/EvalSuitePanel'
import { EvidenceRootCauseInspector } from '../components/EvidenceRootCauseInspector'
import { KnowledgeFlywheelCard } from '../components/KnowledgeFlywheelCard'
import { SignoffModal } from '../components/SignoffModal'
import { VersionHeaderBar } from '../components/VersionHeaderBar'
import { VersionProgressBar } from '../components/VersionProgressBar'
import { WhiteboxTracePanel } from '../components/WhiteboxTracePanel'
import { selectVersion, useLiquidStore, versionKey } from '../store'

export default function VersionWorkspacePage() {
  const { activeScope, activePackSlug, activeVersionId, activeEnvName } = useLiquidStore()
  const key = [activeScope, activePackSlug, activeVersionId, activeEnvName].join('/')
  return <VersionWorkspace key={key} />
}

function VersionWorkspace() {
  const queryClient = useQueryClient()
  const currentProjectId = useAuthStore((s) => s.currentProjectId)
  const { activeScope, activePackSlug, activeVersionId, activeEnvName, setActiveVersionId } = useLiquidStore()
  const [selectedSession, setSelectedSession] = useState('')
  const [selectedStep, setSelectedStep] = useState<RunTraceStepItem | null>(null)
  const [revision, setRevision] = useState<EvalSuiteRevisionData | null>(null)
  const [signoffOpen, setSignoffOpen] = useState(false)
  const [reportOpen, setReportOpen] = useState(false)
  const [livePolling, setLivePolling] = useState(false)

  const { data: versionsData, isFetching: versionsFetching } = useQuery({
    queryKey: ['liquid-versions', currentProjectId ?? 0, activePackSlug],
    queryFn: () => listReleaseVersions(activePackSlug),
    enabled: Boolean(currentProjectId && activePackSlug),
    retry: false,
  })
  const versions = useMemo(() => versionsData?.items || [], [versionsData])

  const preferred = selectVersion(versions, activeVersionId, versionKey(activeScope, activePackSlug))
  // While creation refreshes the list, never use a cached sibling as the active version.
  const activeVersion: ReleaseVersionItem | null = preferred?.id === activeVersionId ? preferred : null

  useEffect(() => {
    if (!versionsFetching && preferred && preferred.id !== activeVersionId) {
      setActiveVersionId(preferred.id)
    }
  }, [preferred, versionsFetching, activeVersionId, setActiveVersionId])

  const { data: persistedRevision = null, isFetched: revFetched } = useQuery({
    queryKey: ['liquid-eval-revision', currentProjectId ?? 0, activePackSlug, activeVersion?.version_code || ''],
    queryFn: () => getLatestEvalRevision(activePackSlug, activeVersion?.version_code),
    enabled: Boolean(currentProjectId && activePackSlug && activeVersion?.version_code),
    retry: false,
  })

  useEffect(() => {
    setRevision(revFetched ? persistedRevision : null)
  }, [persistedRevision, revFetched, activeVersion?.id])

  const readinessQuery = useQuery({
    queryKey: ['liquid-readiness', activeVersion?.id || ''],
    queryFn: () => getVersionReadiness(activeVersion!.id),
    enabled: Boolean(activeVersion?.id),
    retry: false,
  })

  const readiness = readinessQuery.isError || readinessQuery.isFetching ? null : readinessQuery.data ?? null

  const { data: environments = [] } = useQuery({
    queryKey: ['liquid-environments'],
    queryFn: ({ signal }) => fetchEnvironments(signal),
    retry: false,
  })

  const { data: sessionsData } = useQuery({
    queryKey: ['liquid-sessions', currentProjectId, activePackSlug, activeVersion?.id || ''],
    enabled: Boolean(currentProjectId && activePackSlug && versionsData && (activeVersion || !versions.length)),
    queryFn: () =>
      listOrchestrateSessions({
        pack_slug: activePackSlug,
        version_id: activeVersion?.id || undefined,
      }),
    retry: false,
  })
  const sessions = useMemo(() => (sessionsData?.items || []).filter(s =>
    (!s.environment || s.environment === activeEnvName) && (!s.pack_slug || s.pack_slug === activePackSlug)
    && (!('version_id' in s) || (s.version_id ?? '') === (activeVersion?.id ?? '')),
  ), [sessionsData, activeEnvName, activePackSlug, activeVersion?.id])
  const session = sessions.find(s => s.session_id === selectedSession) ?? sessions[0]
  const activeSessionId = String(session?.session_id || '')

  const { data: traceData } = useQuery({
    queryKey: ['liquid-trace', activeSessionId],
    queryFn: () => getOrchestrateTrace(activeSessionId),
    enabled: Boolean(activeSessionId),
    refetchInterval: livePolling ? 2000 : false,
    retry: false,
  })
  const traces = traceData?.steps || []

  const { data: reproPack = null } = useQuery({
    queryKey: ['liquid-repro', activeSessionId],
    queryFn: () => getOrchestrateReproPack(activeSessionId),
    enabled: Boolean(activeSessionId),
    retry: false,
  })

  const { data: releaseDecision = null } = useQuery({
    queryKey: ['liquid-decision', activeSessionId],
    queryFn: () => getOrchestrateReleaseDecision(activeSessionId),
    enabled: Boolean(activeSessionId),
    retry: false,
  })

  const refreshProofState = () => {
    void queryClient.invalidateQueries({ queryKey: ['liquid-versions', currentProjectId ?? 0, activePackSlug] })
    if (activeVersion?.id) {
      void queryClient.invalidateQueries({ queryKey: ['liquid-readiness', activeVersion.id] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-acceptance-report', activeVersion.id] })
    }
    void queryClient.invalidateQueries({ queryKey: ['liquid-defect-ledger'] })
  }

  const handleSessionUpdated = (sid: string) => {
    setSelectedSession(sid)
    void queryClient.invalidateQueries({ queryKey: ['liquid-unified-runs'] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-sessions'] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-trace', sid] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-repro', sid] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-decision', sid] })
    refreshProofState()
  }

  if (preferred && !activeVersion) return <p role="status">正在切换测试版本…</p>

  return (
    <div className="space-y-4">
      <h1 className="sr-only">版本验收工作台</h1>
      <VersionHeaderBar
        versions={versions}
        activeVersion={activeVersion}
        environments={environments}
        onSelectVersion={setActiveVersionId}
        onVersionCreated={(v) => {
          const key = ['liquid-versions', currentProjectId ?? 0, activePackSlug]
          queryClient.setQueryData<Awaited<ReturnType<typeof listReleaseVersions>>>(key, data => {
            const items = [v, ...(data?.items ?? []).filter(item => item.id !== v.id)]
            return { total: items.length, items }
          })
          setActiveVersionId(v.id)
          refreshProofState()
        }}
        onOpenSignoff={() => setSignoffOpen(true)}
      />

      <VersionProgressBar
        readiness={readiness}
        hasVersion={Boolean(activeVersion)}
        onOpenReport={() => setReportOpen(true)}
        onOpenSignoff={() => setSignoffOpen(true)}
      />

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <div className="min-w-0 space-y-4 lg:col-span-8">
          <EvalSuitePanel
            versionId={activeVersion?.id || ''}
            versionCode={activeVersion?.version_code || 'v1.0.0'}
            revision={revision}
            onRevisionChange={(rev) => {
              setRevision(rev)
              refreshProofState()
            }}
            onExecuted={(sid) => handleSessionUpdated(sid)}
          />
          <WhiteboxTracePanel
            versionId={activeVersion?.id || ''}
            sessions={sessions}
            activeSessionId={activeSessionId}
            traces={traces}
            selectedStepId={selectedStep?.id || ''}
            livePolling={livePolling}
            onToggleLivePolling={() => setLivePolling((v) => !v)}
            onSelectSession={(sid) => {
              setSelectedSession(sid)
              setSelectedStep(null)
            }}
            onSelectStep={setSelectedStep}
            onSessionUpdated={handleSessionUpdated}
          />
          <KnowledgeFlywheelCard
            key={activeSessionId}
            sessionId={activeSessionId}
            versionId={activeVersion?.id || ''}
            onApplied={() => refreshProofState()}
          />
        </div>

        <div className="min-w-0 lg:col-span-4">
          <EvidenceRootCauseInspector
            selectedStep={selectedStep && traces.includes(selectedStep) ? selectedStep : null}
            reproPack={reproPack}
            releaseDecision={releaseDecision}
            readiness={readiness}
          />
        </div>
      </div>

      <SignoffModal
        open={signoffOpen}
        version={activeVersion}
        readiness={readiness}
        onClose={() => setSignoffOpen(false)}
        onSigned={() => refreshProofState()}
      />
      <AcceptanceReportModal
        open={reportOpen}
        versionId={activeVersion?.id || ''}
        versionCode={activeVersion?.version_code || ''}
        onClose={() => setReportOpen(false)}
      />
    </div>
  )
}
