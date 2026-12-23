import { useState } from 'react'
import { AlertTriangle, CheckCircle2, XCircle } from 'lucide-react'
import { toast } from 'sonner'
import { signoffReleaseVersion, type ReleaseVersionItem } from '../api'
import { GlassButton, GlassModal } from '../primitives'

interface Props {
  open: boolean
  version: ReleaseVersionItem | null
  onClose: () => void
  onSigned: (updated: ReleaseVersionItem) => void
}

type SignoffChoice = 'GO' | 'CONDITIONAL_GO' | 'NO_GO'

export function SignoffModal({ open, version, onClose, onSigned }: Props) {
  const [status, setStatus] = useState<SignoffChoice>('GO')
  const [note, setNote] = useState('核心链路、对抗基线与证据已核验完成。')
  const [waiverReason, setWaiverReason] = useState('')
  const [waiverApprover, setWaiverApprover] = useState('')
  const [waiverTicket, setWaiverTicket] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const handleConfirm = async () => {
    if (!version) return
    if (status === 'CONDITIONAL_GO' && (!waiverReason.trim() || !waiverApprover.trim())) {
      toast.error('有条件通过（CONDITIONAL_GO）必须填写 P2 豁免原因与审批人')
      return
    }
    setSubmitting(true)
    try {
      const updated = await signoffReleaseVersion(version.id, {
        status,
        sign_note: note.trim(),
        waiver:
          status === 'CONDITIONAL_GO'
            ? { reason: waiverReason.trim(), approver: waiverApprover.trim(), ticket: waiverTicket.trim() }
            : {},
      })
      onSigned(updated)
      onClose()
      toast.success(`版本 ${updated.version_code} 已签发：${updated.status}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '版本签发失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <GlassModal open={open} title={`签发版本结论 · ${version?.version_code || ''}`} onClose={onClose}>
      <div className="grid grid-cols-3 gap-2">
        {[
          { id: 'GO' as SignoffChoice, label: '验收通过', sub: 'GO', Icon: CheckCircle2, color: 'var(--lg-success)' },
          { id: 'CONDITIONAL_GO' as SignoffChoice, label: '有条件通过', sub: '带 P2 豁免', Icon: AlertTriangle, color: 'var(--lg-warning)' },
          { id: 'NO_GO' as SignoffChoice, label: '不通过', sub: 'NO_GO', Icon: XCircle, color: 'var(--lg-danger)' },
        ].map(({ id, label, sub, Icon, color }) => {
          const active = status === id
          return (
            <button
              key={id}
              type="button"
              onClick={() => setStatus(id)}
              className="flex flex-col items-center gap-1 rounded-2xl border p-3 text-center font-semibold transition-colors"
              style={{
                borderColor: active ? color : 'var(--lg-border-outer)',
                background: active ? 'var(--lg-surface-strong)' : 'var(--lg-surface-subtle)',
                color: active ? color : 'var(--lg-text)',
              }}
            >
              <Icon className="size-4" aria-hidden="true" />
              <span>{label}</span>
              <span className="lg-muted font-normal">{sub}</span>
            </button>
          )
        })}
      </div>

      {status === 'CONDITIONAL_GO' && (
        <div className="glass-sub space-y-2 rounded-2xl p-3.5" style={{ borderColor: 'var(--lg-warning)' }}>
          <div className="font-semibold" style={{ color: 'var(--lg-warning)' }}>
            有条件放行审计信息（仅限 P2 非阻塞项，必填）
          </div>
          <input
            aria-label="豁免原因"
            placeholder="豁免原因（必填）"
            value={waiverReason}
            onChange={(e) => setWaiverReason(e.target.value)}
            className="glass-pill w-full rounded-xl px-3 py-2"
          />
          <div className="grid grid-cols-2 gap-2">
            <input
              aria-label="审批人"
              placeholder="审批人（必填）"
              value={waiverApprover}
              onChange={(e) => setWaiverApprover(e.target.value)}
              className="glass-pill rounded-xl px-3 py-2"
            />
            <input
              aria-label="追踪单号"
              placeholder="追踪单号（可选，如 QA-402）"
              value={waiverTicket}
              onChange={(e) => setWaiverTicket(e.target.value)}
              className="glass-pill rounded-xl px-3 py-2 font-mono"
            />
          </div>
        </div>
      )}

      <label className="block space-y-1">
        <span className="font-medium">签发备注</span>
        <input
          aria-label="签发备注"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          className="glass-sub w-full rounded-xl px-3 py-2"
        />
      </label>

      <div className="flex justify-end gap-2 pt-2">
        <GlassButton size="sm" onClick={onClose}>取消</GlassButton>
        <GlassButton variant="success" size="sm" disabled={submitting} onClick={() => void handleConfirm()}>
          {submitting ? '签发中…' : '确认签发并归档'}
        </GlassButton>
      </div>
    </GlassModal>
  )
}
