import { useProjectActions } from '../projectAccess'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { GitCompare, Play, Terminal } from 'lucide-react'
import { useOpenCreatedRun } from '../useOpenCreatedRun'
import { toast } from 'sonner'
import { getPackExtensions, runCrossSystemCheck, runPackProbe } from '../apiRuns'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

export function PackExtensionsCard() {
  const { execute } = useProjectActions()
  const openCreatedRun = useOpenCreatedRun()
  const { activePackSlug, activeEnvName, activeVersionId } = useLiquidStore()
  const [busyId, setBusyId] = useState('')

  const { data, isLoading } = useQuery({
    queryKey: ['liquid-pack-extensions', activePackSlug],
    queryFn: () => getPackExtensions(activePackSlug),
    enabled: Boolean(activePackSlug),
    staleTime: 30_000,
    retry: false,
  })

  const extraEntries = Object.entries(data?.extra_systems || {}).flatMap(([env, urls]) =>
    Object.entries(urls).map(([sys, url]) => ({ env, sys, url })),
  )
  const probes = data?.custom_probes || []
  const checks = data?.cross_checks || []

  const launchProbe = async (probeId: string) => {
    setBusyId(`probe:${probeId}`)
    try {
      const run = await runPackProbe(activePackSlug, probeId, {
        environment: activeEnvName || 'test',
        version_id: activeVersionId || undefined,
      })
      openCreatedRun(run.run_id)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '运行自定义探针失败')
    } finally {
      setBusyId('')
    }
  }

  const launchCheck = async (checkId: string) => {
    setBusyId(`check:${checkId}`)
    try {
      const run = await runCrossSystemCheck({
        pack_slug: activePackSlug,
        check_id: checkId,
        environment: activeEnvName || 'test',
        version_id: activeVersionId || undefined,
      })
      openCreatedRun(run.run_id)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发起跨系统对账失败')
    } finally {
      setBusyId('')
    }
  }

  return (
    <GlassPanel className="min-w-0 space-y-3 p-4 text-xs [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-bold">私有 Pack v2.1 扩展（多系统 · 自定义探针 · 跨系统对账）</span>
        <GlassBadge tone="accent">AST 白名单审计</GlassBadge>
      </div>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <div className="space-y-1.5">
          <div className="lg-muted font-medium">扩展子系统 ({isLoading ? '…' : extraEntries.length})</div>
          {isLoading ? (
            <div className="glass-sub h-20 animate-pulse rounded-xl opacity-60" />
          ) : extraEntries.length === 0 ? (
            <div className="glass-sub rounded-xl p-2.5 lg-muted">未配置额外子系统（可在 project.yaml 的 extra_urls 声明）。</div>
          ) : (
            <div className="max-h-52 space-y-1.5 overflow-y-auto pr-1">
              {extraEntries.map((e) => (
                <div key={`${e.env}-${e.sys}`} title={e.url} className="glass-sub rounded-xl p-2.5">
                  <div className="font-mono font-semibold">{e.sys} ({e.env})</div>
                  <div className="lg-muted truncate font-mono">{e.url}</div>
                </div>
              ))}
            </div>
          )}
        </div>
        <div className="space-y-1.5">
          <div className="lg-muted font-medium">自定义探针 ({isLoading ? '…' : probes.length})</div>
          {isLoading ? (
            <div className="glass-sub h-20 animate-pulse rounded-xl opacity-60" />
          ) : probes.length === 0 ? (
            <div className="glass-sub rounded-xl p-2.5 lg-muted">未注册探针。可将 AST 审计通过的 Python 探针放置于私有包 <span className="font-mono">packs/local/{activePackSlug || '<slug>'}/probes/*.py</span>。</div>
          ) : (
            probes.map((p) => (
              <div key={p.probe_id} className="glass-sub flex items-center justify-between gap-2 rounded-xl p-2.5">
                <div className="min-w-0">
                  <div className="flex items-center gap-1 font-semibold">
                    <Terminal className="size-3 shrink-0" aria-hidden="true" />
                    <span className="truncate">{p.title}</span>
                  </div>
                  <div className="lg-muted font-mono">{p.probe_id}</div>
                </div>
                {execute && <GlassButton size="sm" disabled={busyId === `probe:${p.probe_id}`} onClick={() => void launchProbe(p.probe_id)}>
                  <Play className="size-3" aria-hidden="true" />
                  <span>运行</span>
                </GlassButton>}
              </div>
            ))
          )}
        </div>
        <div className="space-y-1.5">
          <div className="lg-muted font-medium">跨系统对账 ({isLoading ? '…' : checks.length})</div>
          {isLoading ? (
            <div className="glass-sub h-20 animate-pulse rounded-xl opacity-60" />
          ) : checks.length === 0 ? (
            <div className="glass-sub rounded-xl p-2.5 lg-muted">未配置对账模板。可在 <span className="font-mono">packs/local/{activePackSlug || '<slug>'}/cross_checks.yaml</span> 声明多端核对规则。</div>
          ) : (
            checks.map((c) => (
              <div key={c.check_id} className="glass-sub flex items-center justify-between gap-2 rounded-xl p-2.5">
                <div className="min-w-0">
                  <div className="flex items-center gap-1 font-semibold">
                    <GitCompare className="size-3 shrink-0" aria-hidden="true" />
                    <span className="truncate">{c.title}</span>
                  </div>
                  <div className="lg-muted truncate">{c.systems.join(' × ')}</div>
                </div>
                {execute && <GlassButton size="sm" disabled={busyId === `check:${c.check_id}`} onClick={() => void launchCheck(c.check_id)}>
                  <span>对账</span>
                </GlassButton>}
              </div>
            ))
          )}
        </div>
      </div>
    </GlassPanel>
  )
}
