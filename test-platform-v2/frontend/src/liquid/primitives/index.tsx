import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from 'react'
import { X } from 'lucide-react'

type Tone = 'neutral' | 'accent' | 'success' | 'warning' | 'danger'

const TONE_STYLE: Record<Tone, { background: string; color: string }> = {
  neutral: { background: 'var(--lg-neutral-soft)', color: 'var(--lg-muted)' },
  accent: { background: 'var(--lg-accent-soft)', color: 'var(--lg-accent)' },
  success: { background: 'var(--lg-success-soft)', color: 'var(--lg-success)' },
  warning: { background: 'var(--lg-warning-soft)', color: 'var(--lg-warning)' },
  danger: { background: 'var(--lg-danger-soft)', color: 'var(--lg-danger)' },
}

export function GlassPanel({ children, className = '', style, ...rest }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={`glass-panel rounded-3xl ${className}`} style={style} {...rest}>
      {children}
    </div>
  )
}

export function GlassPill({ children, className = '', style, ...rest }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={`glass-pill rounded-full ${className}`} style={style} {...rest}>
      {children}
    </div>
  )
}

interface GlassButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'pill' | 'primary' | 'success' | 'danger'
  size?: 'sm' | 'md'
}

export function GlassButton({
  variant = 'pill',
  size = 'md',
  className = '',
  type = 'button',
  children,
  ...rest
}: GlassButtonProps) {
  const variantClass =
    variant === 'primary'
      ? 'glass-btn-primary font-semibold'
      : variant === 'success'
        ? 'glass-btn-success font-semibold'
        : variant === 'danger'
          ? 'glass-btn-danger font-semibold'
          : 'glass-pill font-medium'
  const sizeClass = size === 'sm' ? 'px-3 py-1.5 text-xs' : 'min-h-11 px-4 py-2 text-xs sm:min-h-0'
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center gap-1.5 rounded-full transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-45 ${variantClass} ${sizeClass} ${className}`}
      {...rest}
    >
      {children}
    </button>
  )
}

export function GlassBadge({
  tone = 'neutral',
  className = '',
  children,
}: {
  tone?: Tone
  className?: string
  children: ReactNode
}) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold ${className}`}
      style={TONE_STYLE[tone]}
    >
      {children}
    </span>
  )
}

export function GlassDrawer({
  open,
  title,
  subtitle,
  onClose,
  children,
}: {
  open: boolean
  title: string
  subtitle?: string
  onClose: () => void
  children: ReactNode
}) {
  if (!open) return null
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      className="fixed inset-0 z-50 flex justify-end backdrop-blur-sm"
      style={{ background: 'var(--lg-backdrop)' }}
    >
      <div className="glass-panel flex h-full w-full max-w-xl flex-col gap-4 overflow-y-auto rounded-none rounded-l-3xl p-6 text-xs">
        <div
          className="flex items-start justify-between gap-3 border-b pb-3"
          style={{ borderColor: 'var(--lg-border-outer)' }}
        >
          <div>
            <h2 className="text-base font-bold">{title}</h2>
            {subtitle && <p className="mt-0.5 lg-muted">{subtitle}</p>}
          </div>
          <GlassButton size="sm" onClick={onClose} aria-label="关闭抽屉">
            <span>关闭</span>
            <X className="size-3.5" aria-hidden="true" />
          </GlassButton>
        </div>
        {children}
      </div>
    </div>
  )
}

export function GlassModal({
  open,
  title,
  onClose,
  children,
}: {
  open: boolean
  title: string
  onClose: () => void
  children: ReactNode
}) {
  if (!open) return null
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      className="fixed inset-0 z-50 flex items-center justify-center p-4 backdrop-blur-sm"
      style={{ background: 'var(--lg-backdrop)' }}
    >
      <div className="glass-panel w-full max-w-lg space-y-4 rounded-3xl p-6 text-xs">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-base font-bold">{title}</h2>
          <GlassButton size="sm" onClick={onClose} aria-label="关闭弹窗">
            <X className="size-3.5" aria-hidden="true" />
          </GlassButton>
        </div>
        {children}
      </div>
    </div>
  )
}
