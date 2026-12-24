import { CheckCircle2, Play } from 'lucide-react'
import type { EvalSuiteRevisionData } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

const DIFF_TONE: Record<string, 'neutral' | 'warning' | 'accent' | 'danger'> = {
  UNCHANGED: 'neutral',
  MODIFIED: 'warning',
  ADDED: 'accent',
  DEPRECATED: 'danger',
}

interface Props {
  revision: EvalSuiteRevisionData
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
  loading,
  executing,
  dimensions,
  dimensionFilter,
  onDimensionChange,
  onFreezeReview,
  onExecuteSuite,
}: Props) {
  const rounds = revision.rounds_summary || []
  return (
    <div className="space-y-2.5 border-t pt-3" style={{ borderColor: 'var(--lg-border-outer)' }}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {revision.review_status !== 'REVIEWED_FROZEN' && (
            <GlassButton variant="success" size="sm" disabled={loading} onClick={onFreezeReview}>
              <CheckCircle2 className="size-3.5" aria-hidden="true" />
              <span>评审通过并冻结基线</span>
            </GlassButton>
          )}
          <GlassButton variant="primary" size="sm" disabled={executing} onClick={onExecuteSuite}>
            <Play className="size-3.5" aria-hidden="true" />
            <span>{executing ? '正在执行评测集…' : '按评测集一键执行'}</span>
          </GlassButton>
          {rounds.map((r) => (
            <GlassBadge key={r.round_no} tone={r.failed > 0 ? 'danger' : 'success'}>
              R{r.round_no}: {r.passed}/{r.total_active} 通过
              {r.pending_backend > 0 ? ` · ${r.pending_backend} 待联调` : ''}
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
            {d === 'all' ? `全部 (${revision.cases.length})` : d}
          </button>
        ))}
      </div>
    </div>
  )
}
