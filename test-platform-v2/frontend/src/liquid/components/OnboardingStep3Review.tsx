import { Rocket, Search, Shield, X } from 'lucide-react'
import type { OnboardingPreflightResult } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

export interface DraftRule {
  id: string
  text: string
  source?: string
  redline: boolean
}

interface Props {
  rules: DraftRule[]
  preflighting: boolean
  preflightRes: OnboardingPreflightResult | null
  finishing: boolean
  onUpdateRule: (id: string, text: string) => void
  onToggleRedline: (id: string) => void
  onRemoveRule: (id: string) => void
  onPreflight: () => void
  onPrev: () => void
  onFinish: () => void
}

function renderCheckDetail(check: OnboardingPreflightResult['checks'][number]) {
  if (Array.isArray(check.details)) {
    return (
      <div className="space-y-1 pt-1 text-[11px]">
        {(check.details as Array<Record<string, unknown>>).map((d, i) => {
          const isReach = Boolean(d.url)
          if (isReach) {
            return (
              <div key={i} className="flex items-center justify-between gap-2 font-mono">
                <span className="min-w-0 truncate">{String(d.endpoint || '')}: {String(d.url || '')}</span>
                <span className="shrink-0" style={{ color: d.ok ? 'var(--lg-success)' : 'var(--lg-danger)' }}>
                  {d.ok ? `HTTP ${d.http_status} (${d.latency_ms}ms)` : `失败 · ${String(d.error || '不可达').slice(0, 48)}`}
                </span>
              </div>
            )
          }
          return (
            <div key={i} className="flex items-center justify-between gap-2 font-mono">
              <span>{String(d.slot || '')}</span>
              <span style={{ color: d.present ? 'var(--lg-success)' : 'var(--lg-warning)' }}>
                {d.present ? '已注入' : '未检测到环境变量'}
              </span>
            </div>
          )
        })}
      </div>
    )
  }
  const obj = (check.details || {}) as Record<string, unknown>
  if (obj.summary) return <div className="lg-muted pt-1 text-[11px]">{String(obj.summary)}</div>
  if (Array.isArray(obj.missing_required) && obj.missing_required.length > 0) {
    return <div className="pt-1 text-[11px]" style={{ color: 'var(--lg-danger)' }}>缺少红线：{obj.missing_required.join('、')}</div>
  }
  return null
}

export function OnboardingStep3Review({
  rules,
  preflighting,
  preflightRes,
  finishing,
  onUpdateRule,
  onToggleRedline,
  onRemoveRule,
  onPreflight,
  onPrev,
  onFinish,
}: Props) {
  return (
    <div className="space-y-4">
      <div className="glass-sub space-y-2 rounded-2xl p-4">
        <div className="font-bold">本次导入 {rules.length} 条资料</div>
        <p className="lg-muted">核对契约与需求后保存。业务断言需在项目知识库确认字段和关系后发布。标记红线会提示复核，平台禁用路径始终受保护。</p>
        <div className="max-h-96 space-y-2 overflow-y-auto">
        {rules.map((r, idx) => (
          <div key={r.id} className="glass-pill flex flex-wrap items-center justify-between gap-2 rounded-xl px-3 py-2">
            {r.source && <span className="lg-muted max-w-40 truncate" title={r.source}>{r.source}</span>}
            <input aria-label={`认知规则-${idx + 1}`} value={r.text} onChange={(e) => onUpdateRule(r.id, e.target.value)} className="min-w-[200px] flex-1 bg-transparent focus:outline-none" />
            <div className="flex items-center gap-1.5">
              <GlassButton size="sm" onClick={() => onToggleRedline(r.id)}>
                {r.redline && <Shield className="size-3" aria-hidden="true" />}
                <span>{r.redline ? '红线' : '常规规则'}</span>
              </GlassButton>
              <GlassButton size="sm" aria-label="删除规则" onClick={() => onRemoveRule(r.id)}>
                <X className="size-3.5" aria-hidden="true" />
              </GlassButton>
            </div>
          </div>
        ))}
        </div>
      </div>

      <div className="glass-sub space-y-3 rounded-2xl p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="font-bold">接入前四项一键体检（Preflight）</div>
            <div className="lg-muted">主端（Web/API）可达即允许完成接入；次要端不可达会降级为 WARN 并列出明细。</div>
          </div>
          <GlassButton variant="primary" onClick={onPreflight} disabled={preflighting}>
            <Search className="size-3.5" aria-hidden="true" />
            <span>{preflighting ? '体检中…' : '立即运行一键体检'}</span>
          </GlassButton>
        </div>
        {preflightRes && (
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {preflightRes.checks.map((c) => (
              <div key={c.key} className="glass-pill space-y-1 rounded-xl px-3 py-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold">{c.title}</span>
                  <GlassBadge tone={c.ok ? 'success' : c.severity === 'BLOCKER' ? 'danger' : 'warning'}>
                    {c.ok ? 'PASS' : c.severity}
                  </GlassBadge>
                </div>
                {renderCheckDetail(c)}
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="flex items-center justify-between">
        <GlassButton onClick={onPrev}>上一步</GlassButton>
        <GlassButton variant="success" disabled={!preflightRes?.ok || finishing} onClick={onFinish}>
          <Rocket className="size-3.5" aria-hidden="true" />
          <span>{finishing ? '创建配置包与版本中…' : '完成接入 · 进入版本测试工作台'}</span>
        </GlassButton>
      </div>
    </div>
  )
}
