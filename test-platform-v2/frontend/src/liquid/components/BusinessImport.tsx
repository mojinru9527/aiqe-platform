import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useAuthStore } from '@/stores/auth'
import { listReleaseVersions } from '../api'
import { businessWorkspace, inheritBusiness, type Revision, type Scope } from '../apiBusiness'
import { GlassButton } from '../primitives'

export function BusinessImport({ scope, saved }: { scope: Scope; saved: (row: Revision) => void }) {
  const project = useAuthStore(s => s.currentProjectId)
  const [from, setFrom] = useState('')
  const versions = useQuery({
    queryKey: ['liquid-versions', project ?? 0, scope.pack_slug],
    queryFn: () => listReleaseVersions(scope.pack_slug),
  })
  const origin = { ...scope, version_id: from === 'unbound' ? undefined : from }
  const source = useQuery({
    queryKey: ['liquid-business', project, origin],
    queryFn: () => businessWorkspace(origin),
    enabled: Boolean(from) && from !== scope.version_id,
    retry: false,
  })
  const action = useMutation({
    mutationFn: (id: string) => inheritBusiness(id, scope),
    onSuccess: saved,
  })
  const rows = source.data?.revisions.filter(r => r.status === 'approved') ?? []
  return <section className="glass-sub space-y-2 rounded-xl p-3" aria-label="引入生效规则">
    <p>仅复制业务定义。将在当前版本重新检查资料和接口，评审通过后再用新证据执行。</p>
    <label className="flex flex-wrap items-center gap-2">来源版本
      <select aria-label="来源版本" className="glass-sub rounded-lg p-1.5" value={from} disabled={action.isPending}
        onChange={e => { action.reset(); setFrom(e.target.value) }}>
        <option value="">请选择</option>
        <option value="unbound">未绑定版本</option>
        {versions.data?.items.filter(v => v.id !== scope.version_id).map(v =>
          <option key={v.id} value={v.id}>{v.version_code} · {v.title}</option>)}
      </select>
    </label>
    {versions.error && <p role="alert">{versions.error.message}</p>}
    {from && (source.isLoading ? <p>读取中…</p> : source.error ? <p role="alert">{source.error.message}</p>
      : !rows.length ? <p>该版本没有生效规则。</p> : rows.map(row =>
        <article key={row.id} className="flex flex-wrap items-center gap-2">
          <strong>{row.title}</strong> · {row.definition.aliases.join('、')} · {row.definition.checks.length} 条断言
          {row.issue ? <span>{row.issue}</span> : <GlassButton size="sm" disabled={action.isPending}
            onClick={() => action.mutate(row.id)}>引入并提交评审</GlassButton>}
        </article>))}
    {action.error && <p role="alert">{action.error.message}</p>}
  </section>
}
