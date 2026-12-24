import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Calendar, CheckCircle2, Download, ShieldAlert, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { listDefectLedger, listReleaseVersions, type ReleaseVersionItem } from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

const STATUS_TONE: Record<string, 'neutral' | 'success' | 'warning' | 'danger'> = {
  TESTING: 'neutral',
  GO: 'success',
  CONDITIONAL_GO: 'warning',
  NO_GO: 'danger',
}

export default function ReleasesArchivePage() {
  const { activePackSlug } = useLiquidStore()

  const { data: versionsData } = useQuery({
    queryKey: ['liquid-versions', activePackSlug],
    queryFn: () => listReleaseVersions(activePackSlug),
    retry: false,
  })
  const { data: ledgerData } = useQuery({
    queryKey: ['liquid-defect-ledger', activePackSlug],
    queryFn: () => listDefectLedger(activePackSlug),
    retry: false,
  })

  const versions = versionsData?.items || []
  const defects = ledgerData?.items || []
  const latestVersionId = versions[0]?.id || ''
  const verifiedFixed = defects.filter((d) => d.status === 'VERIFIED_FIXED')
  const openDefects = defects.filter((d) => d.status === 'OPEN' || d.status === 'FIXED_PENDING_VERIFY')
  const stillReproducible = openDefects.filter(
    (d) =>
      Boolean(d.first_version_id) &&
      ((Boolean(latestVersionId) && d.first_version_id !== latestVersionId) ||
        (Boolean(d.last_version_id) && d.first_version_id !== d.last_version_id)),
  )
  const stillSet = new Set(stillReproducible.map((d) => d.fingerprint))
  const newDefects = openDefects.filter((d) => !stillSet.has(d.fingerprint))
  const waived = defects.filter((d) => d.status === 'WAIVED')

  const exportReport = (ver: ReleaseVersionItem) => {
    const md = [
      `# 版本验收归档报告 · ${ver.version_code}`,
      `- **配置包**: ${ver.pack_slug}`,
      `- **版本标题**: ${ver.title}`,
      `- **签发结论**: ${ver.status}`,
      `- **签发人**: ${ver.signed_by || '未签发'}`,
      `- **签发备注**: ${ver.sign_note || '无'}`,
      `- **知识反哺条数**: ${ver.fed_back_count}`,
      `- **跨版本缺陷账本**: 已验证修复 ${verifiedFixed.length} / 历史遗留仍复现 ${stillReproducible.length} / 本轮新发现 ${newDefects.length} / 已豁免 ${waived.length}`,
    ].join('\n')
    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `release_report_${ver.version_code}.md`
    a.click()
    URL.revokeObjectURL(url)
    toast.success(`已导出 ${ver.version_code} 验收报告`)
  }

  return (
    <div className="space-y-4 text-xs">
      <GlassPanel className="flex flex-wrap items-center justify-between gap-3 p-5">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Calendar className="size-5" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
            <h1 className="text-lg font-bold">版本验收档案 & 跨版本缺陷质量账本</h1>
          </div>
          <p className="lg-muted">
            完整留档每个版本的 GO / CONDITIONAL_GO / NO_GO 签发审计、知识反哺数与跨版本缺陷自动复测状态。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <GlassBadge tone="success">已修复 {verifiedFixed.length}</GlassBadge>
          <GlassBadge tone="warning">遗留复现 {stillReproducible.length}</GlassBadge>
          <GlassBadge tone="danger">本轮新发现 {newDefects.length}</GlassBadge>
          {waived.length > 0 && <GlassBadge tone="neutral">已豁免 {waived.length}</GlassBadge>}
        </div>
      </GlassPanel>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <GlassPanel className="space-y-2.5 p-4">
          <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-success)' }}>
            <CheckCircle2 className="size-4" aria-hidden="true" />
            <span>本轮已验证修复 (VERIFIED_FIXED)</span>
          </div>
          {verifiedFixed.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">暂无已验证修复记录</div>
          ) : (
            verifiedFixed.map((d) => (
              <div key={d.fingerprint} className="glass-sub space-y-1 rounded-2xl p-3">
                <div className="flex items-center justify-between gap-2 font-semibold">
                  <span>{d.title}</span>
                  <GlassBadge tone="success">{d.severity}</GlassBadge>
                </div>
                <div className="lg-muted font-mono">{d.fingerprint.slice(0, 12)}</div>
              </div>
            ))
          )}
        </GlassPanel>

        <GlassPanel className="space-y-2.5 p-4">
          <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-warning)' }}>
            <AlertTriangle className="size-4" aria-hidden="true" />
            <span>历史遗留仍可复现 (STILL_REPRODUCIBLE)</span>
          </div>
          {stillReproducible.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">零历史遗留复现缺陷</div>
          ) : (
            stillReproducible.map((d) => (
              <div key={d.fingerprint} className="glass-sub space-y-1 rounded-2xl p-3">
                <div className="flex items-center justify-between gap-2 font-semibold">
                  <span>{d.title}</span>
                  <GlassBadge tone="warning">{d.severity}</GlassBadge>
                </div>
                {d.root_cause && <p className="lg-muted">根因：{d.root_cause}</p>}
                {d.fix_suggestion && <p style={{ color: 'var(--lg-accent)' }}>建议：{d.fix_suggestion}</p>}
              </div>
            ))
          )}
        </GlassPanel>

        <GlassPanel className="space-y-2.5 p-4">
          <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-danger)' }}>
            <ShieldAlert className="size-4" aria-hidden="true" />
            <span>本轮新发现缺陷 (NEW_DEFECT)</span>
          </div>
          {newDefects.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">
              <span className="inline-flex items-center gap-1">
                <Sparkles className="size-3.5" aria-hidden="true" />
                <span>本轮无新发缺陷</span>
              </span>
            </div>
          ) : (
            newDefects.map((d) => (
              <div key={d.fingerprint} className="glass-sub space-y-1 rounded-2xl p-3">
                <div className="flex items-center justify-between gap-2 font-semibold">
                  <span>{d.title}</span>
                  <GlassBadge tone="danger">{d.severity}</GlassBadge>
                </div>
                {d.root_cause && <p className="lg-muted">根因：{d.root_cause}</p>}
                {d.fix_suggestion && <p style={{ color: 'var(--lg-accent)' }}>建议：{d.fix_suggestion}</p>}
              </div>
            ))
          )}
        </GlassPanel>
      </div>

      <GlassPanel className="space-y-3 p-5">
        <div className="text-sm font-bold">版本签发时间轴 ({versions.length})</div>
        {versions.length === 0 ? (
          <div className="glass-sub rounded-2xl p-4 text-center lg-muted">尚无版本档案记录。</div>
        ) : (
          <div className="space-y-2.5">
            {versions.map((ver) => (
              <div key={ver.id} className="glass-sub flex flex-wrap items-center justify-between gap-3 rounded-2xl p-4">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-bold">{ver.version_code} · {ver.title}</span>
                    <GlassBadge tone={STATUS_TONE[ver.status] || 'neutral'}>{ver.status}</GlassBadge>
                    <GlassBadge tone="accent">反哺知识 {ver.fed_back_count} 条</GlassBadge>
                  </div>
                  <div className="lg-muted">
                    签发人：{ver.signed_by || '待签发'} · 备注：{ver.sign_note || '无'}
                    {ver.waiver?.reason ? ` · 豁免：${String(ver.waiver.reason)}（审批人：${String(ver.waiver.approver || '')}）` : ''}
                  </div>
                </div>
                <GlassButton size="sm" onClick={() => exportReport(ver)}>
                  <Download className="size-3.5" aria-hidden="true" />
                  <span>导出验收报告</span>
                </GlassButton>
              </div>
            ))}
          </div>
        )}
      </GlassPanel>
    </div>
  )
}
