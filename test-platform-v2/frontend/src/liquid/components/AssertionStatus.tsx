import { assertionResult, type assertionCounts } from '../assertionResult'

export function AssertionStatus({ item }: { item: Parameters<typeof assertionResult>[0] }) {
  const { tone, code } = assertionResult(item)
  return <span className="shrink-0 font-mono font-semibold" style={{ color: 'var(--lg-' + tone + ')' }}>{code}</span>
}

export function AssertionCounts({ counts }: { counts: ReturnType<typeof assertionCounts> }) {
  const { failed, blocked, skipped } = counts
  if (!failed && !blocked && !skipped) return null
  return <span className="flex shrink-0 flex-wrap items-center gap-2 font-mono text-[11px]">
    {failed > 0 && <span style={{ color: 'var(--lg-danger)' }}>失败 {failed} 项</span>}
    {blocked > 0 && <span style={{ color: 'var(--lg-warning)' }}>缺证 {blocked} 项</span>}
    {skipped > 0 && <span className="lg-muted">跳过 {skipped} 项</span>}
  </span>
}
