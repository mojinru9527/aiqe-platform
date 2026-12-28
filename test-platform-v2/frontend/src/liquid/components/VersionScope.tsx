import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useAuthStore } from '@/stores/auth'
import { listReleaseVersions } from '../api'
import { selectVersion, useLiquidStore, versionKey } from '../store'

export function VersionScope() {
  const project = useAuthStore(s => s.currentProjectId)
  const { activeScope, activePackSlug, activeVersionId, setActiveVersionId, setActiveRunId, onboardingOpen } = useLiquidStore()
  const key = versionKey(activeScope, activePackSlug)
  const { data, isFetching, isError } = useQuery({
    queryKey: ['liquid-versions', project ?? 0, activePackSlug],
    queryFn: () => listReleaseVersions(activePackSlug),
    enabled: Boolean(project && activePackSlug),
    retry: false,
  })
  useEffect(() => {
    if (isFetching || !data?.items || onboardingOpen) return
    const selected = selectVersion(data.items, activeVersionId, key)
    const id = selected?.id ?? ''
    if (id !== activeVersionId) setActiveVersionId(id)
    try { sessionStorage.setItem(key, id) } catch { /* storage unavailable */ }
  }, [activeVersionId, data, isFetching, key, onboardingOpen, setActiveVersionId])
  if (!activePackSlug || (!isError && !data?.items?.length)) return null
  return <div className="px-3 pb-2">
    <label className="lg-muted flex min-w-0 items-center gap-2 text-xs">
      <span className="shrink-0">测试版本</span>
      <select value={activeVersionId} aria-label="切换测试版本" disabled={isFetching || isError || onboardingOpen}
        onChange={e => { setActiveRunId(''); setActiveVersionId(e.target.value) }}
        className="glass-sub min-w-0 flex-1 truncate rounded-lg px-1.5 py-1.5">
        {isError && <option value="">版本读取失败</option>}
        {data?.items.map(v => <option key={v.id} value={v.id}>{v.version_code}</option>)}
      </select>
    </label>
  </div>
}
