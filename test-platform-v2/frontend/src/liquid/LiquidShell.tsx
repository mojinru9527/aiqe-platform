import { useEffect, useRef, useSyncExternalStore } from 'react'
import { PanelLeft } from 'lucide-react'
import { Outlet, useLocation } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchQaPacks } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { AgentSidebar } from './components/AgentSidebar'
import { OnboardingWizard } from './components/OnboardingWizard'
import { ProjectSettingsDrawer } from './components/ProjectSettingsDrawer'
import { useLiquidStore } from './store'

const compact = '(max-width: 959px)'
function watchScreen(update: () => void) {
  const screen = window.matchMedia?.(compact)
  screen?.addEventListener?.('change', update)
  return () => screen?.removeEventListener?.('change', update)
}
const smallScreen = () => !!window.matchMedia?.(compact).matches

export default function LiquidShell() {
  const narrow = useSyncExternalStore(watchScreen, smallScreen)
  const menu = useRef<HTMLDialogElement>(null)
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
    settingsOpen,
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

  useEffect(() => {
    if (menu.current?.open) menu.current.close()
  }, [location.key, onboardingOpen, settingsOpen])

  const isAgentWorkspace = !onboardingOpen && location.pathname.startsWith('/v3/workspace')

  return (
    <div
      id="liquid-app"
      className={`${theme === 'midnight' ? 'glass-dark' : 'glass-light'} flex h-dvh w-full overflow-hidden ${narrow ? 'flex-col' : ''}`}
    >
      {narrow ? <>
        <header className="glass-sub flex min-h-12 shrink-0 items-center gap-3 px-3 text-sm font-semibold">
          <button type="button" className="flex size-9 shrink-0 items-center justify-center rounded-lg"
            aria-haspopup="dialog" aria-label="展开侧栏" onClick={() => menu.current?.showModal()}>
            <PanelLeft className="size-5" aria-hidden="true" />
          </button>
          <span className="truncate">{activePack?.display_name || 'AIQE'}</span>
          <span className="lg-muted ml-auto text-xs">{activeEnvName}</span>
        </header>
        <dialog className="m-0 h-dvh max-h-dvh w-80 max-w-[90vw] border-0 bg-transparent p-0 backdrop:bg-[var(--lg-backdrop)]"
          style={{ color: 'var(--lg-text)', background: 'var(--lg-surface-strong)' }}
          aria-label="项目与导航" ref={menu} onClick={e => {
            if (e.target === e.currentTarget && e.clientX > e.currentTarget.getBoundingClientRect().right) {
              e.currentTarget.close()
            }
          }}>
          <AgentSidebar packs={packs} packsLoading={isLoading} dismiss={() => menu.current?.close()} />
        </dialog>
      </> : <AgentSidebar packs={packs} packsLoading={isLoading} />}
      <main className="min-h-0 min-w-0 flex-1 overflow-hidden">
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
