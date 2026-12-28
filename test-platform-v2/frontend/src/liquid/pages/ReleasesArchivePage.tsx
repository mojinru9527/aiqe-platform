import { useProjectActions } from '../projectAccess'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Calendar, CheckCircle2, Download, Play, ShieldAlert, Sparkles } from 'lucide-react'
import { useOpenCreatedRun } from '../useOpenCreatedRun'
import { toast } from 'sonner'
import { listDefectLedger, listReleaseVersions, type ReleaseVersionItem } from '../api'
import { updateDefectStatus } from '../apiKnowledge'
import { useAuthStore } from '@/stores/auth'
import { BusinessRetest } from '../components/BusinessRetest'
import type { DefectLedgerEntry } from '../types'
import { createUnifiedRun } from '../apiRuns'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

const STATUS_TONE: Record<string, 'neutral' | 'success' | 'warning' | 'danger'> = {
  TESTING: 'neutral',
  GO: 'success',
  CONDITIONAL_GO: 'warning',
  NO_GO: 'danger',
}

export default function ReleasesArchivePage() {
  const { execute } = useProjectActions()
  const openCreatedRun = useOpenCreatedRun()
  const qc = useQueryClient()
  const { activePackSlug, activeEnvName, activeVersionId } = useLiquidStore()
  const project = useAuthStore(s => s.currentProjectId)

  const { data: versionsData } = useQuery({
    queryKey: ['liquid-versions', project ?? 0, activePackSlug],
    queryFn: () => listReleaseVersions(activePackSlug),
    retry: false,
  })
  const { data: ledgerData } = useQuery({
    queryKey: ['liquid-defect-ledger', activePackSlug, project],
    queryFn: () => listDefectLedger(activePackSlug),
    retry: false,
  })

  const statusMutation = useMutation({
    mutationFn: ({ fp, status }: { fp: string; status: 'ENV_BLOCKED' | 'VERIFIED_FIXED' | 'OPEN' }) =>
      updateDefectStatus(fp, { status, pack_slug: activePackSlug }),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ['liquid-defect-ledger', activePackSlug, project] })
      toast.success(`已更新缺陷状态为 ${res.status === 'ENV_BLOCKED' ? '环境阻塞' : res.status === 'OPEN' ? '待排查' : '已验证修复'}`)
    },
    onError: (err: Error) => toast.error(err.message || '更新缺陷状态失败'),
  })

  const retestDefect = async (title: string, rootCause: string) => {
    try {
      const created = await createUnifiedRun({
        pack_slug: activePackSlug,
        environment: activeEnvName || 'test',
        version_id: activeVersionId || undefined,
        instruction: `复测历史缺陷：${title}${rootCause ? `（关注：${rootCause.slice(0, 80)}）` : ''}`,
      })
      openCreatedRun(created.run_id)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发起复测失败')
    }
  }

  const versions = versionsData?.items || []
  const defects = ledgerData?.items || []
  const latestVersionId = versions[0]?.id || ''
  const verifiedFixed = defects.filter((d) => d.status === 'VERIFIED_FIXED')
  const envBlocked = defects.filter((d) => d.status === 'ENV_BLOCKED')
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
      `- **签发结论**: ${ver.status}`,
      `- **知识反哺条数**: ${ver.fed_back_count}`,
      `- **跨版本缺陷账本**: 已修复 ${verifiedFixed.length} / 遗留复现 ${stillReproducible.length} / 新发现 ${newDefects.length} / 环境阻塞 ${envBlocked.length}`,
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

  const renderActions = (d: DefectLedgerEntry) => d.business_retest ? <BusinessRetest defect={d} /> : execute && (
    <div className="flex flex-wrap gap-1.5 pt-1">
      <GlassButton size="sm" onClick={() => void retestDefect(d.title, d.root_cause || '')}>
        <Play className="size-3" aria-hidden="true" /><span>Agent 复测</span>
      </GlassButton>
      <GlassButton size="sm" disabled={statusMutation.isPending} onClick={() => statusMutation.mutate({ fp: d.fingerprint, status: 'ENV_BLOCKED' })}>
        <span>标环境阻塞</span>
      </GlassButton>
      <GlassButton variant="success" size="sm" disabled={statusMutation.isPending} onClick={() => statusMutation.mutate({ fp: d.fingerprint, status: 'VERIFIED_FIXED' })}>
        <span>标已修复</span>
      </GlassButton>
    </div>
  )

  return (
    <div className="space-y-4 text-xs">
      <GlassPanel className="flex flex-wrap items-center justify-between gap-3 p-5">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Calendar className="size-5" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
            <h1 className="text-lg font-bold">版本验收档案 & 跨版本缺陷质量账本</h1>
          </div>
          <p className="lg-muted">查看签发记录、历史反例与跨版本缺陷状态。</p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <GlassBadge tone="success">已修复 {verifiedFixed.length}</GlassBadge>
          <GlassBadge tone="warning">遗留复现 {stillReproducible.length}</GlassBadge>
          <GlassBadge tone="danger">本轮新发现 {newDefects.length}</GlassBadge>
          {envBlocked.length > 0 && <GlassBadge tone="neutral">环境阻塞 {envBlocked.length}</GlassBadge>}
          {waived.length > 0 && <GlassBadge tone="neutral">已豁免 {waived.length}</GlassBadge>}
        </div>
      </GlassPanel>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <GlassPanel className="space-y-2.5 p-4">
          <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-success)' }}>
            <CheckCircle2 className="size-4" aria-hidden="true" />
            <span>本轮已验证修复</span>
          </div>
          {verifiedFixed.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">暂无已验证修复记录</div>
          ) : (
            verifiedFixed.map((d) => (
              <div key={d.fingerprint} className="glass-sub space-y-1 rounded-2xl p-3">
                <div className="flex items-center justify-between gap-2 font-semibold">
                  <span>{d.title}</span><GlassBadge tone="success">{d.severity}</GlassBadge>
                </div>
                <div className="lg-muted font-mono">{d.fingerprint.slice(0, 12)}</div>
                {d.business_retest && <BusinessRetest defect={d} />}
              </div>
            ))
          )}
        </GlassPanel>

        <GlassPanel className="space-y-2.5 p-4">
          <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-warning)' }}>
            <AlertTriangle className="size-4" aria-hidden="true" />
            <span>历史遗留仍可复现</span>
          </div>
          {stillReproducible.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">零历史遗留复现缺陷</div>
          ) : (
            stillReproducible.map((d) => (
              <div key={d.fingerprint} className="glass-sub space-y-1 rounded-2xl p-3">
                <div className="flex items-center justify-between gap-2 font-semibold">
                  <span>{d.title}</span><GlassBadge tone="warning">{d.severity}</GlassBadge>
                </div>
                {d.root_cause && <p className="lg-muted">根因：{d.root_cause}</p>}
                {renderActions(d)}
              </div>
            ))
          )}
        </GlassPanel>

        <GlassPanel className="space-y-2.5 p-4">
          <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-danger)' }}>
            <ShieldAlert className="size-4" aria-hidden="true" />
            <span>本轮新发现缺陷</span>
          </div>
          {newDefects.length === 0 ? (
            <div className="glass-sub rounded-2xl p-3 lg-muted">
              <span className="inline-flex items-center gap-1"><Sparkles className="size-3.5" aria-hidden="true" /><span>本轮无新发缺陷</span></span>
            </div>
          ) : (
            newDefects.map((d) => (
              <div key={d.fingerprint} className="glass-sub space-y-1 rounded-2xl p-3">
                <div className="flex items-center justify-between gap-2 font-semibold">
                  <span>{d.title}</span><GlassBadge tone="danger">{d.severity}</GlassBadge>
                </div>
                {d.root_cause && <p className="lg-muted">根因：{d.root_cause}</p>}
                {renderActions(d)}
              </div>
            ))
          )}
        </GlassPanel>
      </div>

      {waived.some(d => d.business_retest) && <GlassPanel className="space-y-2 p-4">
        <h3 className="text-sm font-bold">已按需求变更归档</h3>
        {waived.filter(d => d.business_retest).map(d => <div key={d.fingerprint} className="glass-sub space-y-1 rounded-xl p-3">
          <strong>{d.title}</strong>
          <BusinessRetest defect={d} />
        </div>)}
      </GlassPanel>}
      {envBlocked.length > 0 && (
        <GlassPanel className="space-y-2 p-4">
          <div className="text-sm font-bold">环境阻塞记录 ({envBlocked.length})</div>
          <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
            {envBlocked.map((d) => (
              <div key={d.fingerprint} className="glass-sub flex items-center justify-between gap-2 rounded-2xl p-3">
                <span className="min-w-0 truncate">{d.title}</span>
                {execute && <GlassButton size="sm" className="shrink-0 whitespace-nowrap" disabled={statusMutation.isPending} onClick={() => statusMutation.mutate({ fp: d.fingerprint, status: 'OPEN' })}>
                  恢复待查
                </GlassButton>}
              </div>
            ))}
          </div>
        </GlassPanel>
      )}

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
                  <div className="lg-muted">签发人：{ver.signed_by || '待签发'} · 备注：{ver.sign_note || '无'}</div>
                </div>
                <GlassButton size="sm" onClick={() => exportReport(ver)}>
                  <Download className="size-3.5" aria-hidden="true" /><span>导出验收报告</span>
                </GlassButton>
              </div>
            ))}
          </div>
        )}
      </GlassPanel>
    </div>
  )
}
