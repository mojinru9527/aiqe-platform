import { useState } from 'react'
import { toast } from 'sonner'
import { Button } from '@/ui'
import { reviewLanguage, type LanguageDecision, type EvalItemRecord, type EvalSetDetail } from '@/api/evalSets'

type RecordRow = NonNullable<EvalItemRecord['execution_summary']['records']>[number]
const actions = { approve: '确认语义一致', reject: '判定语义错误', revoke: '撤回复核' }

function lines(label: string, value?: string | string[]) {
  return value && <p>{label} · <bdi>{Array.isArray(value) ? value.join(' ／ ') : value}</bdi></p>
}

export function LanguageEvidence({ item, row, editable, onReviewed }: {
  item: EvalItemRecord
  row: RecordRow
  editable: boolean
  onReviewed: (updated: EvalSetDetail) => void
}) {
  const [note, setNote] = useState('')
  const [pending, setPending] = useState(false)
  const device = row.device
  if (!device) return null
  const pair = device.translation
  const approved = device.language_review?.approved && row.outcome === 'PASS'
  const ready = row.gap === 'NEEDS_REVIEW' && row.outcome === 'BLOCKED'
    && row.assertions?.every(a => a.check === '语义复核' ? a.status === 'BLOCKED' : a.status === 'PASS')
  const canReview = editable && item.execution_mode === 'care_evidence' && item.execution_outcome !== 'WAIVED_FAIL'
    && item.executable_spec?.case !== 'TR-20' && row.proof && (approved || ready)
  async function submit(decision: LanguageDecision) {
    if (!canReview || !row.proof || pending || note.trim().length < 6) return
    setPending(true)
    try {
      onReviewed(await reviewLanguage(item.eval_set_id, item.id, {
        proof: row.proof, client: row.client, note: note.trim(), decision,
      }))
      toast.success('复核已记录，放行结论已重算')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '复核失败，请刷新后核对证据')
    } finally {
      setPending(false)
    }
  }
  return <div className="space-y-2 rounded border p-2">
    <strong>双语复核 · {row.client}</strong>
    {device.semantic_assessment && <div>
      <strong>Agent 语义初判 · {{ MATCH: '符合基准', FAIL: '发现语义冲突', REVIEW: '待复核' }[device.semantic_assessment.verdict]}</strong>
      {lines('判定依据', device.semantic_assessment.reasons)}
      <p>放行仍需技术证据和独立双语复核。</p>
    </div>}
    {lines('足球语境对照', device.context_control?.source)}
    {lines('对照中译', device.context_control?.incoming)}
    {lines('来信原文', pair?.source ?? device.source)}
    {lines('工作台中译', pair?.incoming ?? device.incoming ?? device.translations)}
    {lines('回复原文', pair?.draft ?? device.draft)}
    {lines('自动预览', device.auto_preview)}
    {lines('回复译文', pair?.preview ?? device.preview ?? device.previews)}
    {lines('访客实收', pair?.received)}
    {lines('刷新后实收', pair?.restored)}
    {pair?.turns?.map((turn, i) => <div key={i}>
      <strong>续问 {i + 1} · {turn.target}</strong>
      {lines('来信', turn.source)}{lines('中译', turn.incoming)}
      {lines('回复', turn.draft)}{lines('预览', turn.preview)}{lines('实收', turn.received)}
    </div>)}
    {row.review_history?.map(entry => <p key={entry.recorded_at} className="break-all">
      {new Date(entry.recorded_at).toLocaleString()} · 用户 #{entry.reviewer} · {actions[entry.decision as LanguageDecision]}
      {' · '}{entry.note} · SHA-256 {entry.evidence_sha256}
    </p>)}
    {canReview && <>
      <label>请由生成与派发人以外的复核人核对金额、否定、身份和上下文
        <textarea className="mt-1 w-full rounded border p-2" aria-label="双语复核依据"
          value={note} maxLength={500} onChange={e => setNote(e.target.value)} placeholder="填写复核依据，至少 6 字" />
      </label>
      <div className="flex gap-2">
        {(approved ? ['revoke'] as const : ['approve', 'reject'] as const).map(decision =>
          <Button size="sm" type="button" key={decision} disabled={pending || note.trim().length < 6}
            variant={decision === 'approve' ? 'default' : 'outline'} onClick={() => void submit(decision)}>
            {actions[decision]}
          </Button>)}
      </div>
    </>}
  </div>
}
