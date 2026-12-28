import { Bot, Brain, Calendar, FolderKanban, LogOut, Moon, Rocket, Settings, Sun } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router'
import { logoutApi } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { useLiquidStore } from '../store'

const SECONDARY_NAV = [
  { path: '/v3/version', label: '版本验收', Icon: Rocket },
  { path: '/v3/knowledge', label: '项目知识库', Icon: Brain },
  { path: '/v3/automations', label: '自动化用例', Icon: Bot },
  { path: '/v3/releases', label: '版本档案', Icon: Calendar },
] as const

export function SidebarFooter({ healthDot }: { healthDot: string }) {
  const navigate = useNavigate()
  const location = useLocation()
  const user = useAuthStore((s) => s.user)
  const logout = useAuthStore((s) => s.logout)
  const { theme, toggleTheme, openSettings, onboardingOpen, setOnboardingOpen, resetSessionState } = useLiquidStore()

  const handleLogout = async () => {
    await logoutApi().catch(() => undefined)
    resetSessionState()
    logout()
    navigate('/', { replace: true })
  }

  return (
    <>
      <nav aria-label="主工作区" className="shrink-0 space-y-0.5 border-t px-2 py-2 text-xs" style={{ borderColor: 'var(--lg-border-outer)' }}>
        {SECONDARY_NAV.map(({ path, label, Icon }) => {
          const active = !onboardingOpen && location.pathname.startsWith(path)
          return (
            <button
              key={path}
              type="button"
              onClick={() => {
                setOnboardingOpen(false)
                navigate(path)
              }}
              className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left font-medium transition-colors"
              style={{
                background: active ? 'var(--lg-surface-strong)' : 'transparent',
                color: active ? 'var(--lg-text)' : 'var(--lg-muted)',
              }}
            >
              <Icon className="size-3.5 shrink-0" aria-hidden="true" />
              <span>{label}</span>
            </button>
          )
        })}
      </nav>
      <div className="shrink-0 space-y-1 border-t px-2 py-2 text-xs" style={{ borderColor: 'var(--lg-border-outer)' }}>
        <button
          type="button"
          onClick={() => openSettings('envs')}
          className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left"
          style={{ color: 'var(--lg-muted)' }}
          title="目标环境 / AI 模型 / 账号池 / 安全红线"
        >
          <span className="flex items-center gap-2">
            <Settings className="size-3.5 shrink-0" aria-hidden="true" />
            <span>环境与设备</span>
          </span>
          <span className="size-2 rounded-full" style={{ background: healthDot }} />
        </button>
        <div className="flex items-center justify-between px-1">
          <button type="button" onClick={toggleTheme} aria-label="切换液态玻璃主题" className="flex items-center gap-1.5 rounded-md px-1.5 py-1 text-xs" style={{ color: 'var(--lg-muted)' }}>
            {theme === 'daylight' ? <Sun className="size-3.5" aria-hidden="true" /> : <Moon className="size-3.5" aria-hidden="true" />}
            <span>{theme === 'daylight' ? '白昼玻璃' : '暗夜玻璃'}</span>
          </button>
          <div className="flex items-center gap-0.5">
            <button type="button" onClick={() => { setOnboardingOpen(false); navigate('/my-projects') }} aria-label="我的项目" title="我的项目" className="flex size-7 items-center justify-center rounded-md" style={{ color: 'var(--lg-muted)' }}>
              <FolderKanban className="size-3.5" aria-hidden="true" />
            </button>
            {user && (
              <button type="button" onClick={() => void handleLogout()} aria-label="退出登录" title={`退出登录 (${user.username})`} className="flex size-7 items-center justify-center rounded-md" style={{ color: 'var(--lg-muted)' }}>
                <LogOut className="size-3.5" aria-hidden="true" />
              </button>
            )}
          </div>
        </div>
      </div>
    </>
  )
}
