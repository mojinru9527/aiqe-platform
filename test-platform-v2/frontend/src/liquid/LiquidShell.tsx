import { useEffect, useRef } from 'react'
import { Outlet, useLocation } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchQaPacks } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { AgentSidebar } from './components/AgentSidebar'
import { OnboardingWizard } from './components/OnboardingWizard'
import { ProjectSettingsDrawer } from './components/ProjectSettingsDrawer'
import { useLiquidStore } from './store'

export default function LiquidShell() {
  const location = useLocation()
  const queryClient = useQueryClient()
  const {
    theme,
    activePackSlug,
    setActivePackSlug,
    activeEnvName,
    setActiveEnvName,
    setActiveRunId,
    setActiveVersionId,
    onboardingOpen,
    onboardingMode,
    setOnboardingOpen,
  } = useLiquidStore()

  const currentProjectId = useAuthStore((s) => s.currentProjectId)
  const prevProjectRef = useRef<number | null>(currentProjectId)

  useEffect(() => {
    if (prevProjectRef.current !== currentProjectId) {
      prevProjectRef.current = currentProjectId
      setActiveRunId('')
      setActiveVersionId('')
      setActivePackSlug('')
      queryClient.removeQueries({
        predicate: (q) => String(q.queryKey[0] || '').startsWith('liquid-') && q.queryKey[0] !== 'liquid-qa-packs',
      })
    }
  }, [currentProjectId, queryClient, setActivePackSlug, setActiveRunId, setActiveVersionId])

  const { data: packs = [], isFetching, isLoading } = useQuery({
    queryKey: ['liquid-qa-packs', currentProjectId ?? 0],
    queryFn: ({ signal }) => fetchQaPacks(signal),
    enabled: Boolean(currentProjectId),
    retry: false,
  })

  useEffect(() => {
    document.documentElement.dataset.theme = theme === 'midnight' ? 'midnight-glass' : 'daylight-glass'
  }, [theme])

  useEffect(() => {
    if (!isFetching && packs.length > 0 && !packs.some((p) => p.slug === activePackSlug)) {
      const preferred = packs.find((p) => p.db_bound) || packs[0]
      setActivePackSlug(preferred.slug)
    }
  }, [packs, isFetching, activePackSlug, setActivePackSlug])

  const activePack = packs.find((p) => p.slug === activePackSlug)

  useEffect(() => {
    if (!activePack) return
    const envKeys = Object.keys(activePack.environments || {})
    if (envKeys.length > 0 && !envKeys.includes(activeEnvName)) {
      setActiveEnvName(envKeys.includes('test') ? 'test' : envKeys[0])
    }
  }, [activePack, activeEnvName, setActiveEnvName])

  const isAgentWorkspace = !onboardingOpen && location.pathname.startsWith('/v3/workspace')

  return (
    <div
      id="liquid-app"
      className={`${theme === 'midnight' ? 'glass-dark' : 'glass-light'} flex h-screen w-screen overflow-hidden`}
    >
      <AgentSidebar packs={packs} packsLoading={isLoading} />
      <main className="min-w-0 flex-1 overflow-hidden">
        {onboardingOpen ? (
          <div className="h-full overflow-y-auto px-5 py-5">
            <div className="mx-auto max-w-4xl">
              <OnboardingWizard initialPack={onboardingMode === 'supplement' ? activePack : undefined} onComplete={() => setOnboardingOpen(false)} />
            </div>
          </div>
        ) : isAgentWorkspace ? (
          <Outlet />
        ) : (
          <div className="h-full overflow-y-auto px-5 py-5">
            <div className="mx-auto max-w-6xl space-y-5">
              <Outlet />
            </div>
          </div>
        )}
      </main>
      <ProjectSettingsDrawer activePack={activePack} />
    </div>
  )
}
