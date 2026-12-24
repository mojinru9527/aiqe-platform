import { Rocket, Search, Shield, X } from 'lucide-react'
import type { OnboardingPreflightResult } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

export interface DraftRule {
  id: string
  text: string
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
        <div className="font-bold">AI 认知校对（命中资金/越权关键词已自动标为红线，可随时纠偏）</div>
        {rules.map((r, idx) => (
          <div key={r.id} className="glass-pill flex flex-wrap items-center justify-between gap-2 rounded-xl px-3 py-2">
            <input
              aria-label={`认知规则-${idx + 1}`}
              value={r.text}
              onChange={(e) => onUpdateRule(r.id, e.target.value)}
              className="min-w-[200px] flex-1 bg-transparent focus:outline-none"
            />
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

      <div className="glass-sub space-y-3 rounded-2xl p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="font-bold">接入前四项一键体检（Preflight）</div>
            <div className="lg-muted">仅探测本向导填写的目标地址，校验可达性、账号槽位、安全红线与 LLM 配置。</div>
          </div>
          <GlassButton variant="primary" onClick={onPreflight} disabled={preflighting}>
            <Search className="size-3.5" aria-hidden="true" />
            <span>{preflighting ? '体检中…' : '立即运行一键体检'}</span>
          </GlassButton>
        </div>
        {preflightRes && (
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {preflightRes.checks.map((c) => (
              <div key={c.key} className="glass-pill flex items-center justify-between gap-2 rounded-xl px-3 py-2">
                <span className="font-semibold">{c.title}</span>
                <GlassBadge tone={c.ok ? 'success' : c.severity === 'BLOCKER' ? 'danger' : 'warning'}>
                  {c.ok ? 'PASS' : c.severity}
                </GlassBadge>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="flex items-center justify-between">
        <GlassButton onClick={onPrev}>上一步</GlassButton>
        <GlassButton variant="success" disabled={!preflightRes?.ok || finishing} onClick={onFinish}>
          <Rocket className="size-3.5" aria-hidden="true" />
          <span>{finishing ? '创建配置包与版本中…' : '体检通过 · 进入版本测试工作台'}</span>
        </GlassButton>
      </div>
    </div>
  )
}
