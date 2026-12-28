import { useProjectActions } from '../projectAccess'
import { CheckCircle2, Play } from 'lucide-react'
import type { EvalSuiteRevisionData } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

const DIM_LABELS: Record<string, string> = {
  functional: '业务需求',
  lifecycle_ui: '生命周期与前端态',
  admin_ops: '运营后台闭环',
  domain_cross: '业务知识交叉',
  security: '安全基线',
  concurrency: '并发一致性',
  resilience: '隔离与韧性',
  i18n: '多语言/RTL',
  input_boundary: '输入边界',
  media: '视觉与媒体',
  rate_limit: '限流边界',
}

const DIFF_TONE: Record<string, 'neutral' | 'warning' | 'accent' | 'danger'> = {
  UNCHANGED: 'neutral',
  MODIFIED: 'warning',
  ADDED: 'accent',
  DEPRECATED: 'danger',
}

interface Props {
  revision: EvalSuiteRevisionData
  execMode: 'incremental' | 'full'
  loading: boolean
  executing: boolean
  dimensions: string[]
  dimensionFilter: string
  onDimensionChange: (d: string) => void
  onFreezeReview: () => void
  onExecuteSuite: () => void
}

export function EvalSuiteReviewBar({
  revision,
  execMode,
  loading,
  executing,
  dimensions,
  dimensionFilter,
  onDimensionChange,
  onFreezeReview,
  onExecuteSuite,
}: Props) {
  const { execute } = useProjectActions()
  const rounds = revision.rounds_summary || []
  const activeCases = revision.cases.filter((c) => c.diff_status !== 'DEPRECATED')
  const reusableCount = activeCases.filter((c) => c.status === 'PASS' || c.status === 'MANUAL_PASS').length
  const willRunCount = execMode === 'full' ? activeCases.length : activeCases.length - reusableCount
  const willReuseCount = execMode === 'full' ? 0 : reusableCount
  const execLabel = executing
    ? '正在执行评测集…'
    : execMode === 'full'
      ? `全量重跑（全部 ${willRunCount} 条）`
      : `增量执行（实跑 ${willRunCount} 条 · 复用 ${willReuseCount} 条）`

  const dimCounts = revision.cases.reduce<Record<string, number>>((acc, c) => {
    acc[c.dimension] = (acc[c.dimension] || 0) + 1
    return acc
  }, {})

  return (
    <div className="space-y-2.5 border-t pt-3" style={{ borderColor: 'var(--lg-border-outer)' }}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {execute && revision.review_status !== 'REVIEWED_FROZEN' && (
            <GlassButton variant="success" size="sm" disabled={loading} onClick={onFreezeReview}>
              <CheckCircle2 className="size-3.5" aria-hidden="true" />
              <span>评审通过并冻结基线</span>
            </GlassButton>
          )}
          {execute && <GlassButton variant="primary" size="sm" disabled={executing || willRunCount === 0} onClick={onExecuteSuite}>
            <Play className="size-3.5" aria-hidden="true" />
            <span>{execLabel}</span>
          </GlassButton>}
          {rounds.map((r) => (
            <GlassBadge key={r.round_no} tone={r.failed > 0 ? 'danger' : (r.needs_verify ?? 0) > 0 ? 'warning' : 'success'}>
              R{r.round_no}: 实跑 {r.executed_count}
              {(r.reused_pass_count ?? 0) > 0 ? `/复用 ${r.reused_pass_count}` : ''} · 通过 {r.passed}
              {(r.needs_verify ?? 0) > 0 ? ` · 待实测 ${r.needs_verify}` : ''}
              {r.pending_backend > 0 ? ` · 待联调 ${r.pending_backend}` : ''}
            </GlassBadge>
          ))}
        </div>
        <div className="flex flex-wrap gap-1">
          {Object.entries(revision.diff_summary || {}).map(([k, v]) => (
            <GlassBadge key={k} tone={DIFF_TONE[k] || 'neutral'}>
              {k}: {v}
            </GlassBadge>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap gap-1">
        {dimensions.map((d) => (
          <button
            key={d}
            type="button"
            onClick={() => onDimensionChange(d)}
            className="rounded-full px-2.5 py-1 text-xs font-medium transition-colors"
            style={{
              background: dimensionFilter === d ? 'var(--lg-surface-strong)' : 'transparent',
              color: dimensionFilter === d ? 'var(--lg-text)' : 'var(--lg-muted)',
            }}
          >
            {d === 'all' ? `全部 (${revision.cases.length})` : `${DIM_LABELS[d] || d} (${dimCounts[d] || 0})`}
          </button>
        ))}
      </div>
    </div>
  )
}
