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
import { useLiquidStore } from '../store'

export default function VersionWorkspacePage() {
  const queryClient = useQueryClient()
  const currentProjectId = useAuthStore((s) => s.currentProjectId)
  const { activePackSlug, activeVersionId, setActiveVersionId } = useLiquidStore()
  const [activeSessionId, setActiveSessionId] = useState('')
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

  useEffect(() => {
    if (!versionsFetching && versions.length > 0 && !versions.some((v) => v.id === activeVersionId)) {
      setActiveVersionId(versions[0].id)
    }
  }, [versions, versionsFetching, activeVersionId, setActiveVersionId])

  const activeVersion: ReleaseVersionItem | null =
    versions.find((v) => v.id === activeVersionId) || versions[0] || null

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
    queryKey: ['liquid-sessions', activePackSlug, activeVersion?.id || ''],
    queryFn: () =>
      listOrchestrateSessions({
        pack_slug: activePackSlug,
        version_id: activeVersion?.id || undefined,
      }),
    retry: false,
  })
  const sessions = useMemo(() => sessionsData?.items || [], [sessionsData])

  useEffect(() => {
    if (sessions.length > 0 && !sessions.some((s) => String(s.session_id || '') === activeSessionId)) {
      setActiveSessionId(String(sessions[0].session_id || ''))
    }
  }, [sessions, activeSessionId])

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
    setActiveSessionId(sid)
    void queryClient.invalidateQueries({ queryKey: ['liquid-sessions'] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-trace', sid] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-repro', sid] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-decision', sid] })
    refreshProofState()
  }

  return (
    <div className="space-y-4">
      <h1 className="sr-only">版本验收工作台</h1>
      <VersionHeaderBar
        versions={versions}
        activeVersion={activeVersion}
        environments={environments}
        onSelectVersion={setActiveVersionId}
        onVersionCreated={(v) => {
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
              setActiveSessionId(sid)
              setSelectedStep(null)
            }}
            onSelectStep={setSelectedStep}
            onSessionUpdated={handleSessionUpdated}
          />
          <KnowledgeFlywheelCard
            sessionId={activeSessionId}
            versionId={activeVersion?.id || ''}
            onApplied={() => refreshProofState()}
          />
        </div>

        <div className="min-w-0 lg:col-span-4">
          <EvidenceRootCauseInspector
            selectedStep={selectedStep}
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
