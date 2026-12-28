import { assertionLabel } from '../assertionResult'
import { AssertionStatus } from './AssertionStatus'
import { useEffect, useState } from 'react'
import { Bug, Download, FileSearch, ShieldAlert } from 'lucide-react'
import { toast } from 'sonner'
import {
  runRootCauseDrilldown,
  type RootCauseCardData,
  type RunTraceStepItem,
  type VersionReadinessData,
} from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'

interface Props {
  selectedStep: RunTraceStepItem | null
  reproPack: Record<string, unknown> | null
  releaseDecision: Record<string, unknown> | null
  readiness?: VersionReadinessData | null
}

export function EvidenceRootCauseInspector({ selectedStep, reproPack, releaseDecision, readiness }: Props) {
  const [drilling, setDrilling] = useState(false)
  const [rootCauseCard, setRootCauseCard] = useState<RootCauseCardData | null>(null)

  useEffect(() => {
    setRootCauseCard(null)
  }, [selectedStep?.id, selectedStep?.step_id])

  const handleDrilldown = async () => {
    const stepId = selectedStep?.step_id || 'STEP-FAIL'
    const obs = selectedStep?.observation || {}
    setDrilling(true)
    try {
      const card = await runRootCauseDrilldown({
        case_id: stepId,
        title: selectedStep?.thought || `步骤 ${stepId} 异常诊断`,
        failure_reason: String(obs.reason || obs.error || 'assertion_failed: 响应契约或安全头不匹配'),
        http_status: Number(obs.http_status || obs.status || 422),
        response_headers: (obs.headers as Record<string, string>) || {},
        response_body: String(obs.body || ''),
      })
      setRootCauseCard(card)
      toast.success(`已完成 3 步自主根因下钻：${card.root_cause_category}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '根因下钻失败')
    } finally {
      setDrilling(false)
    }
  }

  const handleDownloadRepro = () => {
    const script = String(reproPack?.playwright_repro_script || '')
    if (!script) {
      toast.error('当前会话暂无可导出的脱敏复现脚本')
      return
    }
    const blob = new Blob([script], { type: 'text/x-python' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `repro_${String(reproPack?.session_id || 'session')}.py`
    a.click()
    URL.revokeObjectURL(url)
  }

  const sessionVerdict = String(releaseDecision?.release_verdict || '')
  const sessionGates = Array.isArray(releaseDecision?.blocking_gates) ? (releaseDecision.blocking_gates as string[]) : []
  const readinessGates = (readiness?.blocking_gates ?? []).map((g) => `[${g.code}] ${g.message}`)
  const blockingGates = Array.from(new Set([...readinessGates, ...sessionGates]))
  const verdict =
    sessionVerdict === 'NO_GO' || readiness?.recommended_verdict === 'NO_GO'
      ? 'NO_GO'
      : readiness
        ? readiness.recommended_verdict
        : sessionVerdict || 'PENDING'

  return (
    <aside className="space-y-4 text-xs">
      <GlassPanel className="space-y-3 p-4">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 font-bold text-sm">
            <ShieldAlert className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
            <span>本版本质量门禁</span>
          </div>
          <GlassBadge tone={verdict === 'GO' ? 'success' : verdict === 'NO_GO' ? 'danger' : 'warning'}>
            {verdict}
          </GlassBadge>
        </div>
        {blockingGates.length > 0 ? (
          <div className="space-y-1">
            {blockingGates.map((g) => (
              <div key={g} className="rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-danger-soft)', color: 'var(--lg-danger)' }}>
                {g}
              </div>
            ))}
          </div>
        ) : (
          <p className="lg-muted">无阻断门禁告警，可执行放行评估与三态签发。</p>
        )}
      </GlassPanel>

      <GlassPanel className="space-y-3 p-4">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 font-bold text-sm">
            <FileSearch className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
            <span>失败四件套 & 自主根因下钻卡</span>
          </div>
          <GlassButton size="sm" disabled={drilling || !selectedStep} title={!selectedStep ? '请先在左侧选择一条执行步骤' : '对当前选中步骤执行 3 步根因下钻'} onClick={() => void handleDrilldown()}>
            <Bug className="size-3.5" aria-hidden="true" />
            <span>{drilling ? '下钻中…' : '根因下钻'}</span>
          </GlassButton>
        </div>

        {selectedStep ? (
          <div className="glass-sub space-y-2 rounded-2xl p-3">
            <div className="flex items-center justify-between font-semibold">
              <span className="font-mono">{selectedStep.step_id}</span>
              <GlassBadge tone={selectedStep.status === 'PASS' ? 'success' : selectedStep.status === 'FAIL' ? 'danger' : 'warning'}>{selectedStep.status}</GlassBadge>
            </div>
            <p className="lg-muted">{selectedStep.thought}</p>
            {selectedStep.screenshot_path && (
              <div className="rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-code-bg)' }}>
                截屏证据：{selectedStep.screenshot_path}
              </div>
            )}
            {(selectedStep.assertions || []).length > 0 && (
              <div className="space-y-1 rounded-xl px-2.5 py-1.5" style={{ background: 'var(--lg-code-bg)' }}>
                {(selectedStep.assertions || []).map((a, i) => (
                  <div key={i} className="flex items-center justify-between gap-2 font-mono">
                    <span className="truncate">{assertionLabel(a, i)}</span>
                    <AssertionStatus item={a} />
                  </div>
                ))}
              </div>
            )}
            <div className="overflow-x-auto break-all rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-code-bg)' }}>
              脱敏观测：{JSON.stringify(selectedStep.observation)}
            </div>
          </div>
        ) : (
          <p className="lg-muted">点击左侧任意白盒轨迹步骤，在此查看脱敏四件套、下载 Playwright 脚本并触发 3 步自主根因下钻。</p>
        )}

        {rootCauseCard && (
          <div className="glass-sub space-y-2 rounded-2xl p-3" style={{ borderColor: 'var(--lg-danger)' }}>
            <div className="flex items-center justify-between gap-2">
              <span className="font-bold">{rootCauseCard.root_cause_category}</span>
              <GlassBadge tone={rootCauseCard.severity === 'P0' ? 'danger' : 'warning'}>
                {rootCauseCard.severity} · {Math.round(rootCauseCard.confidence * 100)}%
              </GlassBadge>
            </div>
            <div><span className="font-semibold">现象：</span>{rootCauseCard.phenomenon}</div>
            <div><span className="font-semibold">根因定位：</span>{rootCauseCard.root_cause_summary}</div>
            <div style={{ color: 'var(--lg-success)' }}>
              <span className="font-semibold">修复建议：</span>{rootCauseCard.fix_suggestion}
            </div>
            <div className="space-y-1 pt-1">
              {rootCauseCard.diagnostic_steps.map((ds) => (
                <div key={ds.step_no} className="lg-muted font-mono">
                  [{ds.step_no}/3] {ds.summary}
                </div>
              ))}
            </div>
          </div>
        )}

        <div className="flex justify-end">
          <GlassButton size="sm" onClick={handleDownloadRepro}>
            <Download className="size-3.5" aria-hidden="true" />
            <span>导出脱敏 Playwright 复现脚本</span>
          </GlassButton>
        </div>
      </GlassPanel>
    </aside>
  )
}
