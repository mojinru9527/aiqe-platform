import { useState } from 'react'
import { Check, ChevronDown, ChevronUp, Pencil, Play, RotateCw, UserCheck, X } from 'lucide-react'
import type { EvalCaseRow } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

const DIFF_TONE: Record<string, 'neutral' | 'warning' | 'accent' | 'danger'> = {
  UNCHANGED: 'neutral',
  MODIFIED: 'warning',
  ADDED: 'accent',
  DEPRECATED: 'danger',
}

const STATUS_TONE: Record<string, 'success' | 'danger' | 'warning' | 'neutral'> = {
  PASS: 'success',
  MANUAL_PASS: 'success',
  FAIL: 'danger',
  MANUAL_FAIL: 'danger',
  NEEDS_VERIFY: 'warning',
  PENDING_BACKEND: 'warning',
  STALE_NEED_RETEST: 'warning',
  BLOCKED: 'warning',
}

interface Props {
  item: EvalCaseRow
  canEdit: boolean
  saving: boolean
  onSaveCase: (updated: EvalCaseRow) => Promise<void>
  onRerunCase?: (caseId: string) => Promise<void>
  onDispatchAgent?: (caseId: string) => void
  onManualVerify?: (
    caseId: string,
    status: 'MANUAL_PASS' | 'MANUAL_FAIL' | 'PENDING_BACKEND',
    note: string,
  ) => Promise<void>
}

export function EvalCaseRowItem({ item, canEdit, saving, onSaveCase, onRerunCase, onDispatchAgent, onManualVerify }: Props) {
  const [editing, setEditing] = useState(false)
  const [verifying, setVerifying] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [verifyNote, setVerifyNote] = useState(item.evidence_note || '')
  const [stepsText, setStepsText] = useState((item.steps || []).join('\n'))
  const [oracleText, setOracleText] = useState(
    String((item.oracle as Record<string, unknown>)?.expected_behavior || JSON.stringify(item.oracle || {})),
  )

  const openEdit = () => {
    setStepsText((item.steps || []).join('\n'))
    setOracleText(String((item.oracle as Record<string, unknown>)?.expected_behavior || JSON.stringify(item.oracle || {})))
    setEditing(true)
    setVerifying(false)
  }

  const handleSave = async () => {
    const nextSteps = stepsText.split('\n').map((s) => s.trim()).filter(Boolean)
    await onSaveCase({ ...item, steps: nextSteps, oracle: { ...item.oracle, expected_behavior: oracleText.trim() } })
    setEditing(false)
  }

  const handleVerify = async (status: 'MANUAL_PASS' | 'MANUAL_FAIL' | 'PENDING_BACKEND') => {
    if (!onManualVerify) return
    await onManualVerify(item.case_id, status, verifyNote.trim())
    setVerifying(false)
  }

  const history = item.execution_history || []

  return (
    <div className="glass-sub space-y-1.5 rounded-2xl p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5 font-semibold">
          <span className="font-mono">{item.case_id}</span>
          <span>{item.title}</span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <GlassBadge tone={item.priority === 'P0' ? 'danger' : 'neutral'}>{item.priority}</GlassBadge>
          <GlassBadge tone={DIFF_TONE[item.diff_status] || 'neutral'}>{item.diff_status}</GlassBadge>
          <GlassBadge tone={STATUS_TONE[item.status] || 'neutral'}>
            {item.status === 'NEEDS_VERIFY' ? 'NEEDS_VERIFY · 待实测' : item.status}
          </GlassBadge>
          {item.evidence_source === 'AUTO' && <GlassBadge tone="accent">AI 实跑</GlassBadge>}
          {item.evidence_source === 'MANUAL' && <GlassBadge tone="warning">人工复核</GlassBadge>}
          {onDispatchAgent && item.diff_status !== 'DEPRECATED' && (
            <GlassButton size="sm" disabled={saving} aria-label={`派发Agent实测-${item.case_id}`} onClick={() => onDispatchAgent(item.case_id)}>
              <Play className="size-3" aria-hidden="true" />
              <span>Agent 实测</span>
            </GlassButton>
          )}
          {onRerunCase && item.diff_status !== 'DEPRECATED' && (
            <GlassButton size="sm" disabled={saving} aria-label={`重跑用例-${item.case_id}`} onClick={() => void onRerunCase(item.case_id)}>
              <RotateCw className="size-3" aria-hidden="true" />
              <span>重跑</span>
            </GlassButton>
          )}
          {onManualVerify && item.diff_status !== 'DEPRECATED' && (
            <GlassButton size="sm" aria-label={`人工复核-${item.case_id}`} onClick={() => { setVerifying((v) => !v); setEditing(false) }}>
              <UserCheck className="size-3" aria-hidden="true" />
              <span>复核</span>
            </GlassButton>
          )}
          {canEdit && !editing && (
            <GlassButton size="sm" aria-label={`编辑用例-${item.case_id}`} onClick={openEdit}>
              <Pencil className="size-3" aria-hidden="true" />
              <span>编辑</span>
            </GlassButton>
          )}
        </div>
      </div>

      {item.evidence_note && (
        <div className="rounded-xl px-2.5 py-1.5 text-xs" style={{ background: 'var(--lg-surface-subtle)' }}>
          <span className="font-semibold">证据摘要：</span>
          <span>{item.evidence_note}</span>
        </div>
      )}

      {item.previous_oracle && (
        <div className="rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-warning-soft)' }}>
          旧预期: {JSON.stringify(item.previous_oracle)} → 新预期: {JSON.stringify(item.oracle)}
        </div>
      )}

      {verifying && (
        <div className="space-y-2 border-t pt-2" style={{ borderColor: 'var(--lg-border-outer)' }}>
          <input
            aria-label={`复核说明-${item.case_id}`}
            placeholder="填写实测或人工复核依据（如：联调环境已部署并实测通过）"
            value={verifyNote}
            onChange={(e) => setVerifyNote(e.target.value)}
            className="glass-pill w-full rounded-xl px-3 py-1.5 text-xs focus:outline-none"
          />
          <div className="flex flex-wrap justify-end gap-1.5">
            <GlassButton size="sm" onClick={() => setVerifying(false)}>取消</GlassButton>
            <GlassButton size="sm" disabled={saving} onClick={() => void handleVerify('PENDING_BACKEND')}>标为待联调</GlassButton>
            <GlassButton variant="danger" size="sm" disabled={saving} onClick={() => void handleVerify('MANUAL_FAIL')}>人工不通过</GlassButton>
            <GlassButton variant="success" size="sm" disabled={saving} onClick={() => void handleVerify('MANUAL_PASS')}>人工复核通过</GlassButton>
          </div>
        </div>
      )}

      {editing ? (
        <div className="space-y-2 border-t pt-2" style={{ borderColor: 'var(--lg-border-outer)' }}>
          <label className="block space-y-1">
            <span className="font-medium lg-muted">执行步骤（每行一步）</span>
            <textarea aria-label={`编辑步骤-${item.case_id}`} rows={3} value={stepsText} onChange={(e) => setStepsText(e.target.value)} className="glass-pill w-full rounded-xl px-2.5 py-1.5 font-mono text-xs focus:outline-none" />
          </label>
          <label className="block space-y-1">
            <span className="font-medium lg-muted">预期 Oracle 断言</span>
            <input aria-label={`编辑预期-${item.case_id}`} value={oracleText} onChange={(e) => setOracleText(e.target.value)} className="glass-pill w-full rounded-xl px-2.5 py-1.5 text-xs focus:outline-none" />
          </label>
          <div className="flex justify-end gap-1.5">
            <GlassButton size="sm" onClick={() => setEditing(false)}><X className="size-3" aria-hidden="true" /><span>取消</span></GlassButton>
            <GlassButton variant="success" size="sm" disabled={saving} onClick={() => void handleSave()}><Check className="size-3" aria-hidden="true" /><span>{saving ? '保存中…' : '持久化保存'}</span></GlassButton>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {item.steps?.length > 0 && <div className="lg-muted text-xs">步骤({item.steps.length})：{item.steps.join(' → ')}</div>}
          {history.length > 0 && (
            <button type="button" onClick={() => setHistoryOpen((v) => !v)} className="inline-flex items-center gap-1 font-medium" style={{ color: 'var(--lg-accent)' }}>
              {historyOpen ? <ChevronUp className="size-3" aria-hidden="true" /> : <ChevronDown className="size-3" aria-hidden="true" />}
              <span>执行记录 ({history.length})</span>
            </button>
          )}
        </div>
      )}

      {historyOpen && history.length > 0 && (
        <div className="space-y-1 rounded-xl p-2 font-mono text-xs" style={{ background: 'var(--lg-code-bg)' }}>
          {history.map((h, i) => (
            <div key={`${h.executed_at}-${i}`}>
              [R{h.round_no} · {h.evidence_source} · {h.status}] {h.observation || ''}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
