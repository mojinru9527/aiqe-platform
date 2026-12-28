import { useEffect, useRef, useSyncExternalStore } from 'react'
import { PanelLeft } from 'lucide-react'
import { Link, Navigate, Outlet, useLocation } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchQaPacks } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { AgentSidebar } from './components/AgentSidebar'
import { OnboardingWizard } from './components/OnboardingWizard'
import { ProjectSettingsDrawer } from './components/ProjectSettingsDrawer'
import { useLiquidStore } from './store'
import { ProjectAccess, useCurrentProjectActions } from './projectAccess'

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
    activeScope,
    bindScope,
    onboardingOpen,
    onboardingMode,
    settingsOpen,
    setOnboardingOpen,
  } = useLiquidStore()

  const currentProjectId = useAuthStore((s) => s.currentProjectId)
  const access = useCurrentProjectActions()
  const user = useAuthStore(s => s.user?.id)
  const scope = user && currentProjectId ? user + '/' + currentProjectId : ''
  const selectingProject = ['/my-projects', '/v3/projects'].includes(location.pathname.replace(/\/$/, ''))

  useEffect(() => {
    if (activeScope === scope) return
    queryClient.removeQueries({
      predicate: ({ queryKey: [key] }) => String(key).startsWith('liquid-')
        && key !== 'liquid-qa-packs' && key !== 'liquid-business-access',
    })
    bindScope(scope)
  }, [activeScope, scope, bindScope, queryClient])

  const { data: packs = [], isFetching, isLoading, error: packsError, refetch } = useQuery({
    queryKey: ['liquid-qa-packs', scope],
    queryFn: ({ signal }) => fetchQaPacks(signal),
    enabled: Boolean(scope && !access.error && !access.loading),
    retry: false,
  })

  useEffect(() => {
    document.documentElement.dataset.theme = theme === 'midnight' ? 'midnight-glass' : 'daylight-glass'
  }, [theme])

  useEffect(() => {
    if (activeScope !== scope || isFetching || packsError || access.loading || access.error) return
    if (packs.some(p => p.slug === activePackSlug)) return
    const preferred = packs.find(p => p.db_bound) ?? packs[0]
    // A sample-only fallback must not shadow a project's first real pack on the next visit.
    setActivePackSlug(preferred?.slug ?? '', Boolean(preferred?.db_bound))
  }, [scope, activeScope, packs, isFetching, packsError, activePackSlug, setActivePackSlug, access.loading, access.error])

  const activePack = packs.find((p) => p.slug === activePackSlug)

  useEffect(() => {
    if (!activePack || activeScope !== scope) return
    const envKeys = Object.keys(activePack.environments || {})
    if (envKeys.length > 0 && !envKeys.includes(activeEnvName)) {
      setActiveEnvName(envKeys.includes('test') ? 'test' : envKeys[0])
    }
  }, [activePack, activeEnvName, activeScope, scope, setActiveEnvName])

  useEffect(() => {
    if (menu.current?.open) menu.current.close()
  }, [location.key, onboardingOpen, settingsOpen])

  if (!currentProjectId && !selectingProject) return <Navigate replace to="/my-projects" />
  // Do not mount queries for a previous project, even for a frame while restoring its successor.
  const waiting = activeScope !== scope || (!activePack && Boolean(activePackSlug || packs.length || isLoading))
  const problem = access.error || packsError
  if (!selectingProject && !problem && (waiting || access.loading)) {
    return <p role="status" className="m-6 text-sm">正在读取项目配置与权限…</p>
  }

  if (problem && !selectingProject) {
    return <div role="alert" className="m-6 space-y-3 text-sm">
      <p>{access.error ? '无法确认当前项目的操作权限。' : '无法读取项目配置包。'}{problem.message}</p>
      <button type="button" className="mr-4 underline" onClick={() => void (access.error ? access.refresh() : refetch())}>重试</button>
      <Link to="/my-projects" className="underline">我的项目</Link>
    </div>
  }
  const showSidebar = !problem && !waiting && !access.loading

  const isAgentWorkspace = !onboardingOpen && location.pathname.startsWith('/v3/workspace')

  return (
    <ProjectAccess.Provider value={access.actions}>
      <div
        id="liquid-app"
        className={`${theme === 'midnight' ? 'glass-dark' : 'glass-light'} flex h-dvh w-full overflow-hidden ${narrow ? 'flex-col' : ''}`}
      >
        {!showSidebar ? null : narrow ? <>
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
          {showSidebar && onboardingOpen && access.actions.onboard ? (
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
        {showSidebar && <ProjectSettingsDrawer activePack={activePack} />}
      </div>
    </ProjectAccess.Provider>
  )
}
