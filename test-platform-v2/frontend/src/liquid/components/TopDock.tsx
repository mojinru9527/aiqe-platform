import { Bot, Brain, Calendar, FolderKanban, LogOut, Moon, Plus, Rocket, Settings, Sun } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router'
import { logoutApi } from '@/api/auth'
import type { QaPackSummary } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { GlassButton } from '../primitives'
import { useLiquidStore } from '../store'

const NAV_TABS = [
  { path: '/v3/version', label: '版本测试', Icon: Rocket },
  { path: '/v3/knowledge', label: '项目知识库', Icon: Brain },
  { path: '/v3/automations', label: '自动化用例', Icon: Bot },
  { path: '/v3/releases', label: '版本档案', Icon: Calendar },
] as const

export function TopDock({ packs, packsLoading = false }: { packs: QaPackSummary[]; packsLoading?: boolean }) {
  const navigate = useNavigate()
  const location = useLocation()
  const user = useAuthStore((s) => s.user)
  const logout = useAuthStore((s) => s.logout)
  const {
    theme,
    toggleTheme,
    activePackSlug,
    setActivePackSlug,
    openSettings,
    onboardingOpen,
    setOnboardingOpen,
    resetSessionState,
  } = useLiquidStore()

  const handleLogout = async () => {
    await logoutApi().catch(() => undefined)
    resetSessionState()
    logout()
    navigate('/', { replace: true })
  }

  return (
    <header className="sticky top-0 z-30 px-4 pt-3 pb-2">
      <div className="glass-panel mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2 rounded-2xl px-3 py-2 lg:flex-nowrap">
        <div className="flex min-w-0 items-center gap-2">
          <button
            type="button"
            onClick={() => {
              setOnboardingOpen(false)
              navigate('/v3/version')
            }}
            className="flex shrink-0 items-center gap-2 text-left"
          >
            <div className="glass-btn-primary flex size-8 items-center justify-center rounded-xl text-xs font-bold">
              AQ
            </div>
            <div className="leading-tight">
              <div className="text-sm font-bold tracking-tight whitespace-nowrap">
                AIQE <span className="lg-muted text-xs font-normal">v3.2</span>
              </div>
              <div className="lg-muted hidden text-xs 2xl:block">资深测试 AI 搭档</div>
            </div>
          </button>

          <span className="lg-muted hidden opacity-40 sm:inline">/</span>

          <div className="flex min-w-0 items-center gap-1.5 text-xs">
            <select
              aria-label="切换项目配置包"
              value={packs.length === 0 ? '' : activePackSlug}
              onChange={(e) => setActivePackSlug(e.target.value)}
              className="glass-pill max-w-[140px] cursor-pointer truncate rounded-full px-2.5 py-1.5 text-xs font-medium focus:outline-none"
              style={{ color: 'var(--lg-text)' }}
            >
              {packs.length === 0 ? (
                <option value="">{packsLoading ? '加载配置包…' : '未选择项目'}</option>
              ) : (
                packs.map((p) => (
                  <option key={p.slug} value={p.slug}>
                    {p.display_name}
                  </option>
                ))
              )}
            </select>
            <GlassButton
              size="sm"
              onClick={() => setOnboardingOpen(!onboardingOpen)}
              style={{ color: 'var(--lg-accent)' }}
            >
              <Plus className="size-3.5" aria-hidden="true" />
              <span className="whitespace-nowrap">导入新项目</span>
            </GlassButton>
          </div>
        </div>

        <nav
          aria-label="主工作区"
          className="glass-sub flex shrink-0 items-center gap-0.5 overflow-x-auto whitespace-nowrap rounded-full p-1"
        >
          {NAV_TABS.map(({ path, label, Icon }) => {
            const active = !onboardingOpen && location.pathname.startsWith(path)
            return (
              <button
                key={path}
                type="button"
                onClick={() => {
                  setOnboardingOpen(false)
                  navigate(path)
                }}
                className="inline-flex items-center gap-1 rounded-full px-2 py-1.5 text-xs font-medium transition-colors"
                style={{
                  background: active ? 'var(--lg-surface-strong)' : 'transparent',
                  color: active ? 'var(--lg-text)' : 'var(--lg-muted)',
                  boxShadow: active ? 'var(--lg-shadow-sm)' : 'none',
                }}
              >
                <Icon className="size-3.5" aria-hidden="true" />
                <span>{label}</span>
              </button>
            )
          })}
        </nav>

        <div className="flex shrink-0 items-center gap-1.5">
          <GlassButton
            size="sm"
            onClick={() => {
              setOnboardingOpen(false)
              navigate('/my-projects')
            }}
            title="管理我的项目空间"
            aria-label="我的项目"
          >
            <FolderKanban className="size-3.5" aria-hidden="true" />
            <span className="hidden 2xl:inline">我的项目</span>
          </GlassButton>
          <GlassButton size="sm" onClick={() => openSettings('envs')} title="目标环境 / AI 模型 / 账号池 / 安全红线">
            <Settings className="size-3.5" aria-hidden="true" />
            <span className="whitespace-nowrap">项目设置</span>
          </GlassButton>
          <GlassButton size="sm" onClick={toggleTheme} aria-label="切换液态玻璃主题">
            {theme === 'daylight' ? (
              <Sun className="size-3.5" aria-hidden="true" />
            ) : (
              <Moon className="size-3.5" aria-hidden="true" />
            )}
            <span className="whitespace-nowrap">{theme === 'daylight' ? '白昼玻璃' : '暗夜玻璃'}</span>
          </GlassButton>
          {user && (
            <GlassButton size="sm" onClick={() => void handleLogout()} title={`退出登录 (${user.username})`} aria-label="退出登录">
              <LogOut className="size-3.5" aria-hidden="true" />
            </GlassButton>
          )}
        </div>
      </div>
    </header>
  )
}
