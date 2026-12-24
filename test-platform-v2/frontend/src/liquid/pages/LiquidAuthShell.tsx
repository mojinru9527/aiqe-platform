import { useEffect, type ReactNode } from 'react'
import { Link } from 'react-router'
import { Moon, Sun } from 'lucide-react'
import { GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

interface Props {
  title: string
  subtitle?: string
  maxWidthClass?: string
  children: ReactNode
  footer?: ReactNode
}

export function LiquidAuthShell({
  title,
  subtitle,
  maxWidthClass = 'max-w-[380px]',
  children,
  footer,
}: Props) {
  const { theme, toggleTheme } = useLiquidStore()

  useEffect(() => {
    document.documentElement.dataset.theme = theme === 'midnight' ? 'midnight-glass' : 'daylight-glass'
  }, [theme])

  return (
    <div
      id="liquid-app"
      className={`${theme === 'midnight' ? 'glass-dark' : 'glass-light'} flex min-h-[100dvh] flex-col bg-background px-4`}
    >
      <header className="pt-4">
        <div className="glass-panel mx-auto flex max-w-5xl items-center justify-between gap-3 rounded-2xl px-4 py-2.5">
          <Link to="/" className="flex items-center gap-2.5">
            <div className="glass-btn-primary flex size-8 items-center justify-center rounded-xl text-xs font-bold">
              AQ
            </div>
            <div className="leading-tight">
              <div className="text-sm font-bold tracking-tight">
                AIQE <span className="lg-muted text-xs font-normal">v3.2</span>
              </div>
              <div className="lg-muted text-xs">资深测试 AI 搭档</div>
            </div>
          </Link>
          <GlassButton size="sm" onClick={toggleTheme} aria-label="切换液态玻璃主题">
            {theme === 'daylight' ? (
              <Sun className="size-3.5" aria-hidden="true" />
            ) : (
              <Moon className="size-3.5" aria-hidden="true" />
            )}
            <span>{theme === 'daylight' ? '白昼玻璃' : '暗夜玻璃'}</span>
          </GlassButton>
        </div>
      </header>

      <main className="flex flex-1 items-center justify-center py-8">
        <GlassPanel data-slot="card" className={`w-full ${maxWidthClass} space-y-5 p-6 sm:p-7`}>
          <div className="space-y-1 text-center">
            <h1 className="text-xl font-bold tracking-tight">{title}</h1>
            {subtitle && <p className="lg-muted text-xs">{subtitle}</p>}
          </div>
          <div>{children}</div>
          {footer && (
            <div className="border-t pt-4 text-center text-xs" style={{ borderColor: 'var(--lg-border-outer)' }}>
              {footer}
            </div>
          )}
        </GlassPanel>
      </main>
    </div>
  )
}
