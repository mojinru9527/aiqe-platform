import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchEnvironments } from '@/api/environment'
import {
  getLatestEvalRevision,
  getOrchestrateReleaseDecision,
  getOrchestrateReproPack,
  getOrchestrateTrace,
  listOrchestrateSessions,
  listReleaseVersions,
  type EvalSuiteRevisionData,
  type ReleaseVersionItem,
  type RunTraceStepItem,
} from '../api'
import { EvalSuitePanel } from '../components/EvalSuitePanel'
import { EvidenceRootCauseInspector } from '../components/EvidenceRootCauseInspector'
import { KnowledgeFlywheelCard } from '../components/KnowledgeFlywheelCard'
import { SignoffModal } from '../components/SignoffModal'
import { VersionHeaderBar } from '../components/VersionHeaderBar'
import { WhiteboxTracePanel } from '../components/WhiteboxTracePanel'
import { useLiquidStore } from '../store'

export default function VersionWorkspacePage() {
  const queryClient = useQueryClient()
  const { activePackSlug, activeVersionId, setActiveVersionId } = useLiquidStore()
  const [activeSessionId, setActiveSessionId] = useState('')
  const [selectedStep, setSelectedStep] = useState<RunTraceStepItem | null>(null)
  const [revision, setRevision] = useState<EvalSuiteRevisionData | null>(null)
  const [signoffOpen, setSignoffOpen] = useState(false)
  const [livePolling, setLivePolling] = useState(false)

  const { data: versionsData } = useQuery({
    queryKey: ['liquid-versions', activePackSlug],
    queryFn: () => listReleaseVersions(activePackSlug),
    retry: false,
  })
  const versions = versionsData?.items || []

  useEffect(() => {
    if (versions.length > 0 && !versions.some((v) => v.id === activeVersionId)) {
      setActiveVersionId(versions[0].id)
    }
  }, [versions, activeVersionId, setActiveVersionId])

  const activeVersion: ReleaseVersionItem | null =
    versions.find((v) => v.id === activeVersionId) || versions[0] || null

  const { data: persistedRevision = null } = useQuery({
    queryKey: ['liquid-eval-revision', activePackSlug, activeVersion?.version_code || ''],
    queryFn: () => getLatestEvalRevision(activePackSlug, activeVersion?.version_code),
    enabled: Boolean(activePackSlug),
    retry: false,
  })

  useEffect(() => {
    if (persistedRevision) {
      setRevision(persistedRevision)
    }
  }, [persistedRevision])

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
  const sessions = sessionsData?.items || []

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

  const refreshVersions = () => {
    void queryClient.invalidateQueries({ queryKey: ['liquid-versions', activePackSlug] })
  }

  const handleSessionUpdated = (sid: string) => {
    setActiveSessionId(sid)
    void queryClient.invalidateQueries({ queryKey: ['liquid-sessions'] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-trace', sid] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-repro', sid] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-decision', sid] })
  }

  return (
    <div className="space-y-4">
      <VersionHeaderBar
        versions={versions}
        activeVersion={activeVersion}
        environments={environments}
        onSelectVersion={setActiveVersionId}
        onVersionCreated={(v) => {
          setActiveVersionId(v.id)
          refreshVersions()
        }}
        onOpenSignoff={() => setSignoffOpen(true)}
      />

      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-12">
        <div className="min-w-0 space-y-4 lg:col-span-8">
          <EvalSuitePanel
            versionCode={activeVersion?.version_code || 'v1.0.0'}
            revision={revision}
            onRevisionChange={(rev) => setRevision(rev)}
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
            onApplied={() => refreshVersions()}
          />
        </div>

        <div className="min-w-0 lg:col-span-4">
          <EvidenceRootCauseInspector
            selectedStep={selectedStep}
            reproPack={reproPack}
            releaseDecision={releaseDecision}
          />
        </div>
      </div>

      <SignoffModal
        open={signoffOpen}
        version={activeVersion}
        onClose={() => setSignoffOpen(false)}
        onSigned={() => refreshVersions()}
      />
    </div>
  )
}
