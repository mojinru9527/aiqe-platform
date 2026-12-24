import { useEffect } from 'react'
import { Outlet } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { fetchQaPacks } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { OnboardingWizard } from './components/OnboardingWizard'
import { ProjectSettingsDrawer } from './components/ProjectSettingsDrawer'
import { TopDock } from './components/TopDock'
import { useLiquidStore } from './store'

export default function LiquidShell() {
  const {
    theme,
    activePackSlug,
    setActivePackSlug,
    onboardingOpen,
    setOnboardingOpen,
  } = useLiquidStore()

  const currentProjectId = useAuthStore((s) => s.currentProjectId)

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
      setActivePackSlug(packs[0].slug)
    }
  }, [packs, isFetching, activePackSlug, setActivePackSlug])

  const activePack = packs.find((p) => p.slug === activePackSlug)

  return (
    <div
      id="liquid-app"
      className={`${theme === 'midnight' ? 'glass-dark' : 'glass-light'} flex min-h-screen flex-col`}
    >
      <TopDock packs={packs} packsLoading={isLoading} />
      <main className="mx-auto w-full max-w-7xl min-w-0 flex-1 space-y-5 px-4 py-4">
        {onboardingOpen ? (
          <OnboardingWizard onComplete={() => setOnboardingOpen(false)} />
        ) : (
          <Outlet />
        )}
      </main>
      <ProjectSettingsDrawer activePack={activePack} />
    </div>
  )
}
