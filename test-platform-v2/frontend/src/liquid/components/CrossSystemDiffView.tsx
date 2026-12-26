interface DiffRow {
  system_key?: string
  label?: string
  role?: string
  status?: string
  http_status?: number
  extracted?: unknown
  expected?: unknown
  headers?: Record<string, string>
  conflict?: boolean
  error?: string
}

interface Props {
  title: string
  outcome: string
  reason: string
  rows: DiffRow[]
}

export function CrossSystemDiffView({ title, outcome, reason, rows }: Props) {
  const outcomeColor =
    outcome === 'PASS' ? 'var(--lg-success)' : outcome === 'FAIL' ? 'var(--lg-danger)' : 'var(--lg-warning)'

  return (
    <div className="mx-auto flex h-full max-w-2xl flex-col justify-center gap-4">
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="font-semibold">{title || '跨系统一致性对账'}</span>
        <span className="font-mono font-semibold" style={{ color: outcomeColor }}>
          {outcome}
        </span>
      </div>

      <div className="divide-y overflow-hidden rounded-2xl border" style={{ borderColor: 'var(--lg-border-outer)', background: 'var(--lg-surface-strong)' }}>
        {rows.map((row, idx) => {
          const isBad = Boolean(row.conflict) || row.status === 'FAIL' || row.status === 'CONFLICT'
          const isBlocked = row.status === 'BLOCKED'
          const valColor = isBad ? 'var(--lg-danger)' : isBlocked ? 'var(--lg-warning)' : 'var(--lg-success)'
          const cacheMeta = [
            row.headers?.['x-cache'] ? `x-cache: ${row.headers['x-cache']}` : '',
            row.headers?.age ? `age=${row.headers.age}s` : '',
            row.headers?.etag ? `etag=${row.headers.etag}` : '',
          ]
            .filter(Boolean)
            .join(' · ')
          return (
            <div
              key={`${row.system_key || idx}-${idx}`}
              className="flex items-center justify-between gap-3 px-4 py-3.5 text-xs"
              style={{ background: isBad ? 'var(--lg-danger-soft)' : 'transparent' }}
            >
              <div className="min-w-0 space-y-0.5">
                <div className="flex items-center gap-2">
                  <span className="font-medium">{row.label || row.system_key}</span>
                  <span className="lg-muted font-mono">{row.role || 'anonymous'}</span>
                </div>
                <div className="lg-muted truncate font-mono">
                  {row.error || cacheMeta || `HTTP ${row.http_status || 0}`}
                </div>
              </div>
              <div className="shrink-0 text-right font-mono">
                <div className="font-semibold" style={{ color: valColor }}>
                  {row.extracted === undefined || row.extracted === null ? row.status : JSON.stringify(row.extracted)}
                </div>
                {row.expected !== undefined && row.expected !== null && isBad && (
                  <div className="lg-muted">预期: {JSON.stringify(row.expected)}</div>
                )}
              </div>
            </div>
          )
        })}
      </div>

      {reason && <p className="lg-muted text-xs leading-relaxed">{reason}</p>}
    </div>
  )
}
