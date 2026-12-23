import { useState } from 'react'
import { Check, Pencil, X } from 'lucide-react'
import type { EvalCaseRow } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

const DIFF_TONE: Record<string, 'neutral' | 'warning' | 'accent' | 'danger'> = {
  UNCHANGED: 'neutral',
  MODIFIED: 'warning',
  ADDED: 'accent',
  DEPRECATED: 'danger',
}

interface Props {
  item: EvalCaseRow
  canEdit: boolean
  saving: boolean
  onSaveCase: (updated: EvalCaseRow) => Promise<void>
}

export function EvalCaseRowItem({ item, canEdit, saving, onSaveCase }: Props) {
  const [editing, setEditing] = useState(false)
  const [stepsText, setStepsText] = useState((item.steps || []).join('\n'))
  const [oracleText, setOracleText] = useState(
    String((item.oracle as Record<string, unknown>)?.expected_behavior || JSON.stringify(item.oracle || {})),
  )

  const openEdit = () => {
    setStepsText((item.steps || []).join('\n'))
    setOracleText(
      String((item.oracle as Record<string, unknown>)?.expected_behavior || JSON.stringify(item.oracle || {})),
    )
    setEditing(true)
  }

  const handleSave = async () => {
    const nextSteps = stepsText
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean)
    await onSaveCase({
      ...item,
      steps: nextSteps,
      oracle: { ...item.oracle, expected_behavior: oracleText.trim() },
    })
    setEditing(false)
  }

  return (
    <div className="glass-sub space-y-1.5 rounded-2xl p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-semibold">
          <span className="font-mono">{item.case_id}</span>
          <span>{item.title}</span>
        </div>
        <div className="flex items-center gap-1.5">
          <GlassBadge tone={item.priority === 'P0' ? 'danger' : 'neutral'}>{item.priority}</GlassBadge>
          <GlassBadge tone={DIFF_TONE[item.diff_status] || 'neutral'}>{item.diff_status}</GlassBadge>
          <GlassBadge
            tone={item.status === 'PASS' ? 'success' : item.status === 'STALE_NEED_RETEST' ? 'warning' : 'neutral'}
          >
            {item.status}
          </GlassBadge>
          {canEdit && !editing && (
            <GlassButton size="sm" aria-label={`编辑用例-${item.case_id}`} onClick={openEdit}>
              <Pencil className="size-3" aria-hidden="true" />
              <span>编辑</span>
            </GlassButton>
          )}
        </div>
      </div>

      {item.previous_oracle && (
        <div className="rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-warning-soft)' }}>
          旧预期: {JSON.stringify(item.previous_oracle)} → 新预期: {JSON.stringify(item.oracle)}
        </div>
      )}

      {editing ? (
        <div className="space-y-2 border-t pt-2" style={{ borderColor: 'var(--lg-border-outer)' }}>
          <label className="block space-y-1">
            <span className="font-medium lg-muted">执行步骤（每行一步）</span>
            <textarea
              aria-label={`编辑步骤-${item.case_id}`}
              rows={3}
              value={stepsText}
              onChange={(e) => setStepsText(e.target.value)}
              className="glass-pill w-full rounded-xl px-2.5 py-1.5 font-mono text-xs focus:outline-none"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-medium lg-muted">预期 Oracle 断言</span>
            <input
              aria-label={`编辑预期-${item.case_id}`}
              value={oracleText}
              onChange={(e) => setOracleText(e.target.value)}
              className="glass-pill w-full rounded-xl px-2.5 py-1.5 text-xs focus:outline-none"
            />
          </label>
          <div className="flex justify-end gap-1.5">
            <GlassButton size="sm" onClick={() => setEditing(false)}>
              <X className="size-3" aria-hidden="true" />
              <span>取消</span>
            </GlassButton>
            <GlassButton variant="success" size="sm" disabled={saving} onClick={() => void handleSave()}>
              <Check className="size-3" aria-hidden="true" />
              <span>{saving ? '保存中…' : '持久化保存'}</span>
            </GlassButton>
          </div>
        </div>
      ) : (
        item.steps?.length > 0 && (
          <div className="lg-muted text-xs">
            步骤({item.steps.length})：{item.steps.join(' → ')}
          </div>
        )
      )}
    </div>
  )
}
