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

export const TERMINAL_STATUSES = new Set(['COMPLETED', 'FAILED', 'CANCELLED'])
const RUNNING_EVENTS = new Set(['step_started', 'step_finished', 'thought', 'run_resumed', 'frame_updated', 'sandbox_output'])

export function deriveLiveStatus(snapshotStatus: string, events: Array<{ event_type: string }>): string {
  if (TERMINAL_STATUSES.has(snapshotStatus)) return snapshotStatus
  let derived = snapshotStatus
  for (const ev of events) {
    if (ev.event_type === 'run_completed') derived = 'COMPLETED'
    else if (ev.event_type === 'run_failed') derived = 'FAILED'
    else if (ev.event_type === 'run_cancelled') derived = 'CANCELLED'
    else if (ev.event_type === 'run_paused') derived = 'PAUSED'
    else if (ev.event_type === 'confirm_required') derived = 'AWAITING_CONFIRM'
    else if (ev.event_type === 'clarification_required') derived = 'AWAITING_CLARIFICATION'
    else if (RUNNING_EVENTS.has(ev.event_type)) derived = 'RUNNING'
  }
  return derived
}
