import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { toast } from 'sonner'
import { reviewChangedFinding } from '../apiBusiness'
import { createUnifiedRun } from '../apiRuns'
import { GlassButton } from '../primitives'
import { useLiquidStore } from '../store'
import type { DefectLedgerEntry } from '../types'
import { HistoryLink } from './BusinessReview'
import { TextField } from './BusinessFields'

export function BusinessRetest({ defect }: { defect: DefectLedgerEntry }) {
  const data = defect.business_retest!
  const [note, setNote] = useState('')
  const { activePackSlug, activeEnvName, activeVersionId, setActiveRunId } = useLiquidStore()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const scope = { pack_slug: activePackSlug, environment: activeEnvName || 'test', version_id: activeVersionId || undefined }
  const test = useMutation({
    mutationFn: () => createUnifiedRun({ ...scope, instruction: '重新核对 ' + data.subject + ' ' + data.rule_key }),
    onSuccess: result => {
      const now = useLiquidStore.getState()
      if (now.activePackSlug !== activePackSlug || now.activeEnvName !== activeEnvName || now.activeVersionId !== activeVersionId) return
      setActiveRunId(result.run_id)
      navigate('/v3/workspace')
    },
  })
  const review = useMutation({
    mutationFn: () => reviewChangedFinding(defect.fingerprint, { ...scope, run_id: data.changed_rule_run!, note }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['liquid-defect-ledger'] })
      void qc.invalidateQueries({ queryKey: ['liquid-versions'] })
      toast.success('已按新要求归档，原反例仍可追溯')
    },
  })
  if ((defect.last_version_id || '') !== activeVersionId || scope.environment !== 'test') {
    return <p>请切换到缺陷所在版本和测试环境复测。</p>
  }
  const pendingChange = !!data.changed_rule_run && defect.status === 'FIXED_PENDING_VERIFY'
  return <section aria-label="业务反例复测" className="space-y-2 break-all">
    <p>断言 {data.check_id} · 原反例 <HistoryLink id={data.run_id} /></p>
    {data.verified_run && <p>复测通过 <HistoryLink id={data.verified_run} /></p>}
    {data.changed_rule_run && <p>新规则复测 <HistoryLink id={data.changed_rule_run} /></p>}
    {data.change_note && <p>{data.change_reviewer} · {data.change_note}</p>}
    {['OPEN', 'FIXED_PENDING_VERIFY'].includes(defect.status) &&
      <GlassButton size="sm" onClick={() => test.mutate()} disabled={test.isPending}>按当前规则复测原对象</GlassButton>}
    {test.error && <p role="alert">{test.error.message}</p>}
    {pendingChange && <>
      <p>判定条件已变化。请核对两次证据和修订依据，确认后按需求变更豁免，保留原始失败记录。</p>
      <TextField label="原要求被替代的依据" value={note} onChange={setNote} />
      <GlassButton size="sm" onClick={() => review.mutate()} disabled={note.trim().length < 5 || review.isPending}>
        确认按需求变更归档
      </GlassButton>
      {review.error && <p role="alert">{review.error.message}</p>}
    </>}
  </section>
}
