import { useState } from 'react'
import type { UnifiedRunClarification } from '../apiRuns'
import type { PlanProvenance } from './PlanProvenanceBar'
import { GlassButton } from '../primitives'
import { TextField } from './BusinessFields'

const labels: Record<string, string> = {
  confirm_execute: '确认执行（含自动回滚）',
  downgrade_readonly: '降级为纯只读检查',
  confirm_prod_canary: '确认生产受控金丝雀执行',
  switch_to_test: '切换至测试环境执行',
  readonly_only: '仅执行只读检查',
}

export function BusinessClarification({ q, provenance, send }: {
  q: UnifiedRunClarification; provenance?: PlanProvenance | null; send: (value: string) => Promise<void>
}) {
  const [value, setValue] = useState('')
  const [pending, setPending] = useState(false)
  const select = async (v: string) => {
    setPending(true)
    try { await send(v.trim()) } finally { setPending(false) }
  }
  if (q.question_id === 'business_subject' && !q.options.length) {
    return <div className="flex flex-wrap items-end gap-2">
      <TextField label="本次核验对象编号" value={value} onChange={setValue} />
      <GlassButton size="sm" variant="primary" disabled={pending || !value.trim()} onClick={() => void select(value)}>补充编号并执行</GlassButton>
    </div>
  }
  return <>{(q.options.length ? q.options : ['confirm_execute']).map((opt, idx) => {
    const choice = provenance?.choices?.find(c => c.key === opt)
    return <div key={opt}>
      <GlassButton size="sm" variant={idx ? 'pill' : 'primary'} disabled={pending} onClick={() => void select(opt)}>
        {choice?.title || labels[opt] || opt}
      </GlassButton>
      {choice && <div className="lg-muted mt-1 text-xs">{choice.words.join('、')} · {choice.rationale || choice.key}</div>}
    </div>
  })}</>
}
