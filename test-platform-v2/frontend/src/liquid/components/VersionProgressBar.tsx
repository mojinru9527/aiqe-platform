import { useProjectActions } from '../projectAccess'
import { CheckCircle2, Clock, FileSpreadsheet, ShieldAlert } from 'lucide-react'
import type { VersionReadinessData } from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'

interface Props {
  readiness: VersionReadinessData | null
  hasVersion: boolean
  onOpenReport: () => void
  onOpenSignoff: () => void
}

const STAGE_STYLE: Record<string, { bg: string; color: string }> = {
  DONE: { bg: 'var(--lg-success-soft)', color: 'var(--lg-success)' },
  IN_PROGRESS: { bg: 'var(--lg-accent-soft)', color: 'var(--lg-accent)' },
  BLOCKED: { bg: 'var(--lg-danger-soft)', color: 'var(--lg-danger)' },
  PENDING: { bg: 'var(--lg-surface-subtle)', color: 'var(--lg-muted)' },
}

const VERDICT_TONE: Record<string, 'success' | 'warning' | 'danger'> = {
  GO: 'success',
  CONDITIONAL_GO: 'warning',
  NO_GO: 'danger',
}

export function VersionProgressBar({ readiness, hasVersion, onOpenReport, onOpenSignoff }: Props) {
  const { execute } = useProjectActions()
  if (!hasVersion) return null

  const stages = readiness?.stages || [
    { key: 'requirements', label: '需求拆解', status: 'PENDING' },
    { key: 'review', label: '评测评审', status: 'PENDING' },
    { key: 'execution', label: '执行取证', status: 'PENDING' },
    { key: 'defects', label: '缺陷收敛', status: 'PENDING' },
    { key: 'signoff', label: '门禁签发', status: 'PENDING' },
  ]
  const req = readiness?.requirements
  const exec = readiness?.execution
  const def = readiness?.defects
  const gates = readiness?.blocking_gates || []
  const rec = readiness?.recommended_verdict || 'NO_GO'

  return (
    <GlassPanel className="space-y-3 p-4 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-bold">版本交付证明流水线</span>
          <GlassBadge tone={VERDICT_TONE[rec] || 'danger'}>
            门禁建议：{rec}
          </GlassBadge>
          {readiness?.review?.review_status === 'REVIEWED_FROZEN' && (
            <GlassBadge tone="success">
              基线已冻结 · {readiness.review.reviewed_by}
            </GlassBadge>
          )}
        </div>
        <div className="flex items-center gap-2">
          <GlassButton size="sm" onClick={onOpenReport}>
            <FileSpreadsheet className="size-3.5" aria-hidden="true" />
            <span>验收报告预览 / 导出</span>
          </GlassButton>
          {execute && <GlassButton variant="success" size="sm" onClick={onOpenSignoff}>
            <CheckCircle2 className="size-3.5" aria-hidden="true" />
            <span>门禁签发</span>
          </GlassButton>}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        {stages.map((st, idx) => {
          const style = STAGE_STYLE[st.status] || STAGE_STYLE.PENDING
          return (
            <div
              key={st.key}
              className="flex items-center justify-between rounded-xl px-3 py-2 font-semibold"
              style={{ background: style.bg, color: style.color }}
            >
              <span>{idx + 1}. {st.label}</span>
              {st.status === 'DONE' ? (
                <CheckCircle2 className="size-3.5 shrink-0" aria-hidden="true" />
              ) : st.status === 'BLOCKED' ? (
                <ShieldAlert className="size-3.5 shrink-0" aria-hidden="true" />
              ) : (
                <Clock className="size-3.5 shrink-0" aria-hidden="true" />
              )}
            </div>
          )
        })}
      </div>

      {readiness && (
        <div className="flex flex-wrap items-center gap-2 pt-0.5">
          <span className="glass-pill rounded-full px-2.5 py-1">
            需求覆盖：{req?.covered ?? 0}/{req?.total ?? 0}（{Math.round((req?.coverage_rate ?? 0) * 100)}%）
          </span>
          <span className="glass-pill rounded-full px-2.5 py-1">
            执行进度：{exec?.executed_count ?? 0}/{exec?.total_active ?? 0}（通过率 {Math.round((exec?.pass_rate ?? 0) * 100)}%）
          </span>
          <span className="glass-pill rounded-full px-2.5 py-1">
            证据溯源：AI 实跑 {exec?.auto_count ?? 0} · 人工复核 {exec?.manual_count ?? 0}
          </span>
          {(exec?.needs_verify_count ?? 0) > 0 && (
            <GlassBadge tone="warning">待实测（需浏览器/人工）{exec?.needs_verify_count} 项</GlassBadge>
          )}
          {(exec?.pending_backend_count ?? 0) > 0 && (
            <GlassBadge tone="warning">待后端联调 {exec?.pending_backend_count} 项</GlassBadge>
          )}
          <span className="glass-pill rounded-full px-2.5 py-1">
            未闭环缺陷：P0={def?.open_p0 ?? 0} · P1={def?.open_p1 ?? 0} · 已修复={def?.fixed_count ?? 0}
          </span>
        </div>
      )}

      {gates.length > 0 && (
        <div
          className="space-y-1 rounded-2xl px-3 py-2"
          style={{ background: 'var(--lg-warning-soft)', color: 'var(--lg-warning)' }}
        >
          <div className="font-semibold">当前 GO 阻断项（{gates.length}）：</div>
          {gates.map((g) => (
            <div key={g.code} className="leading-snug">
              · [{g.code}] {g.message}
            </div>
          ))}
        </div>
      )}
    </GlassPanel>
  )
}
