const STATUS_META: Record<string, { label: string; color: string }> = {
  QUEUED: { label: '排队中', color: 'var(--lg-accent)' },
  RUNNING: { label: '执行中', color: 'var(--lg-accent)' },
  PAUSED: { label: '已暂停', color: 'var(--lg-warning)' },
  AWAITING_CONFIRM: { label: '等待确认', color: 'var(--lg-warning)' },
  AWAITING_CLARIFICATION: { label: '待补充澄清', color: 'var(--lg-warning)' },
  COMPLETED: { label: '已完成，待核实', color: 'var(--lg-warning)' },
  FAILED: { label: '已失败', color: 'var(--lg-danger)' },
  CANCELLED: { label: '已终止', color: 'var(--lg-muted)' },
}

export function runStatus(status: string, releaseVerdict: string) {
  const baseMeta = STATUS_META[status] || { label: status, color: 'var(--lg-muted)' }
  return status === 'COMPLETED' && releaseVerdict === 'NO_GO'
      ? { label: '未通过 (NO_GO)', color: 'var(--lg-danger)' }
      : status === 'COMPLETED' && releaseVerdict === 'NEEDS_INFO'
        ? { label: '待核实 / 阻塞', color: 'var(--lg-warning)' }
        : status === 'COMPLETED' && releaseVerdict === 'GO'
          ? { label: '验收通过 (GO)', color: 'var(--lg-success)' }
          : baseMeta
}
