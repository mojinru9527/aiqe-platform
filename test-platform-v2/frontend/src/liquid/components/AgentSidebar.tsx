import { useProjectActions } from '../projectAccess'
import { useQuery } from '@tanstack/react-query'
import { PanelLeft, Plus } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router'
import type { QaPackSummary } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { getQaHealthSummary, listUnifiedRuns, type UnifiedRunSummary } from '../apiRuns'
import { useLiquidStore } from '../store'
import { VersionScope } from './VersionScope'
import { SidebarFooter } from './SidebarFooter'

function statusDotColor(run: Pick<UnifiedRunSummary, 'status' | 'release_verdict' | 'failed_count' | 'blocked_count'>): string {
  const st = run.status
  const v = run.release_verdict || ''
  if (st === 'FAILED' || v === 'NO_GO' || (run.failed_count ?? 0) > 0) return 'var(--lg-danger)'
  if (v === 'NEEDS_INFO' || (run.blocked_count ?? 0) > 0) return 'var(--lg-warning)'
  if (st.startsWith('AWAITING') || st === 'PAUSED') return 'var(--lg-warning)'
  if (st === 'RUNNING' || st === 'QUEUED') return 'var(--lg-accent)'
  if (st === 'GO' || (st === 'COMPLETED' && v === 'GO')) return 'var(--lg-success)'
  return 'var(--lg-muted)'
}

export function AgentSidebar({ packs, packsLoading = false, dismiss }: {
  packs: QaPackSummary[]; packsLoading?: boolean; dismiss?: () => void
}) {
  const { execute, onboard } = useProjectActions()
  const navigate = useNavigate()
  const location = useLocation()
  const {
    activePackSlug,
    setActivePackSlug,
    activeEnvName,
    activeVersionId,
    activeRunId,
    setActiveRunId,
    sidebarCollapsed,
    toggleSidebar,
    onboardingOpen,
    setOnboardingOpen,
    openOnboarding,
  } = useLiquidStore()
  const currentProjectId = useAuthStore((s) => s.currentProjectId)

  const { data: runsData } = useQuery({
    queryKey: ['liquid-unified-runs', currentProjectId ?? 0, activePackSlug, activeVersionId],
    queryFn: () => listUnifiedRuns({ pack_slug: activePackSlug || undefined, version_id: activeVersionId || undefined, limit: 30 }),
    enabled: Boolean(currentProjectId && activePackSlug),
    retry: false,
  })

  const { data: health } = useQuery({
    queryKey: ['liquid-health-summary', currentProjectId ?? 0, activePackSlug, activeEnvName],
    queryFn: () => getQaHealthSummary({ pack_slug: activePackSlug, environment: activeEnvName, probe_env: true }),
    enabled: Boolean(currentProjectId && activePackSlug),
    staleTime: 25_000,
    retry: false,
  })

  const runs = runsData?.items || []
  const envUnreachable = health?.env_status === 'unreachable'
  const aiErrored = health?.ai_health?.status === 'error'
  const healthDot =
    envUnreachable || aiErrored
      ? 'var(--lg-danger)'
      : health?.llm_verified && health?.env_status === 'healthy'
        ? 'var(--lg-success)'
        : 'var(--lg-warning)'

  const handleNewMission = () => {
    setOnboardingOpen(false)
    setActiveRunId('')
    navigate('/v3/workspace')
  }

  const handleOpenRun = (runId: string) => {
    setOnboardingOpen(false)
    setActiveRunId(runId)
    navigate('/v3/workspace')
  }

  if (sidebarCollapsed && !dismiss) {
    return (<>
      <div hidden><VersionScope /></div>
      <button
        type="button"
        onClick={toggleSidebar}
        aria-label="展开侧栏"
        title="展开侧栏"
        className="glass-pill fixed top-3 left-3 z-30 flex size-8 items-center justify-center rounded-lg"
        style={{ color: 'var(--lg-text)' }}
      >
        <PanelLeft className="size-4" aria-hidden="true" />
      </button>
    </>)
  }

  return (
    <aside
      aria-label="主侧边栏"
      className={`flex h-full min-h-[31rem] shrink-0 flex-col border-r ${dismiss ? 'w-full' : 'w-[240px]'}`}
      style={{
        background: 'var(--lg-surface)',
        borderColor: 'var(--lg-border-outer)',
        backdropFilter: 'blur(24px) saturate(180%)',
      }}
    >
      <div className="flex h-12 shrink-0 items-center justify-between gap-1.5 px-3">
        <div className="flex min-w-0 items-center gap-2">
          <button type="button" onClick={handleNewMission} className="glass-btn-primary flex size-6 shrink-0 items-center justify-center rounded-md text-xs font-bold">
            AQ
          </button>
          <select
            aria-label="切换项目配置包"
            value={packs.length === 0 ? '' : activePackSlug}
            onChange={(e) => {
              setActivePackSlug(e.target.value)
              setActiveRunId('')
            }}
            className="min-w-0 flex-1 cursor-pointer truncate bg-transparent text-xs font-semibold focus:outline-none"
            style={{ color: 'var(--lg-text)' }}
          >
            {packs.length === 0 ? (
              <option value="">{packsLoading ? '加载中…' : '未选择项目'}</option>
            ) : (
              packs.map((p) => (
                <option key={p.slug} value={p.slug}>
                  {p.display_name}
                </option>
              ))
            )}
          </select>
        </div>
        <div className="flex shrink-0 items-center gap-0.5">
          {onboard && <button type="button" onClick={() => (onboardingOpen ? setOnboardingOpen(false) : openOnboarding('new'))} title="导入新项目" aria-label="导入新项目" className="flex size-7 items-center justify-center rounded-md" style={{ color: 'var(--lg-muted)' }}>
            <Plus className="size-4" aria-hidden="true" />
          </button>}
          <button type="button" onClick={dismiss ?? toggleSidebar} title="收起侧栏" aria-label="收起侧栏" className="flex size-7 items-center justify-center rounded-md" style={{ color: 'var(--lg-muted)' }}>
            <PanelLeft className="size-4" aria-hidden="true" />
          </button>
        </div>
      </div>

      <VersionScope />
      {execute && <div className="px-2.5 pb-2">
        <button type="button" onClick={handleNewMission} className="glass-sub flex w-full items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium" style={{ color: 'var(--lg-text)' }}>
          <Plus className="size-3.5" style={{ color: 'var(--lg-muted)' }} aria-hidden="true" />
          <span>新建测试</span>
        </button>
      </div>}

      <div className="min-h-0 flex-1 overflow-y-auto px-2 py-1">
        <div className="lg-muted px-2 pb-1 text-xs font-medium">最近测试任务</div>
        {runs.length === 0 ? (
          <div className="lg-muted px-2 py-3 text-xs opacity-75">{execute ? '暂无任务，发送一句指令开始' : '暂无可查看的任务'}</div>
        ) : (
          <div className="space-y-0.5">
            {runs.map((run) => {
              const active = !onboardingOpen && location.pathname.startsWith('/v3/workspace') && activeRunId === run.run_id
              return (
                <button
                  key={run.run_id}
                  type="button"
                  onClick={() => handleOpenRun(run.run_id)}
                  className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors"
                  style={{ background: active ? 'var(--lg-surface-strong)' : 'transparent', color: active ? 'var(--lg-text)' : 'var(--lg-muted)' }}
                >
                  <span className="size-1.5 shrink-0 rounded-full" style={{ background: statusDotColor(run) }} />
                  <span className="truncate">{run.title || run.run_id}</span>
                </button>
              )
            })}
          </div>
        )}
      </div>

      <SidebarFooter healthDot={healthDot} />
    </aside>
  )
}
