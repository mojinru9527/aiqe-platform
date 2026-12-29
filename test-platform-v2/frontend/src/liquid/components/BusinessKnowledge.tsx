import { useProjectActions } from '../projectAccess'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { BookOpenCheck, Plus } from 'lucide-react'
import { toast } from 'sonner'
import { useAuthStore } from '@/stores/auth'
import { businessWorkspace, dismissObservation, type Revision, type Scope } from '../apiBusiness'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { ServiceLibrary } from './ServiceLibrary'
import { BusinessImport } from './BusinessImport'
import { BusinessEditor, type EditorState } from './BusinessEditor'
import { BusinessReview, HistoryLink } from './BusinessReview'

const tabs = { approved: '生效规则', stale: '需复核', pending: '候选评审', signals: '任务观察', history: '变更历史' }
type Tab = keyof typeof tabs
const kinds: Record<string, string> = {
  verified: '复核通过', counterexample: '业务反例', drift: '字段或证据异常', gap: '未覆盖要求',
  page_hint: '页面与接口线索', document: '待核对资料', model: '模型建议', contract: '契约变化',
}

export function BusinessKnowledge({ scope }: { scope: Scope }) {
  const { execute, review, onboard } = useProjectActions()
  const project = useAuthStore(s => s.currentProjectId)
  const queryClient = useQueryClient()
  const [importing, setImporting] = useState(false)
  const [tab, setTab] = useState<Tab>()
  const [editing, setEditing] = useState<EditorState>()
  const query = useQuery({
    queryKey: ['liquid-business', project, scope],
    queryFn: () => businessWorkspace(scope),
    refetchInterval: current => current.state.data?.library?.discovery?.streams ? 10000 : false,
    enabled: scope.environment === 'test',
    retry: false,
  })
  const reload = () => {
    void query.refetch()
    for (const key of ['liquid-versions', 'liquid-knowledge-feedback', 'liquid-eval-revision']) {
      void queryClient.invalidateQueries({ queryKey: [key] })
    }
  }
  const dismiss = useMutation({
    mutationFn: (id: string) => dismissObservation(id, scope),
    onSuccess: reload,
    onError: err => toast.error(err.message),
  })
  function saved(row: Revision) {
    setEditing(undefined)
    setImporting(false)
    setTab(row.status === 'approved' ? 'approved' : row.status === 'pending' ? 'pending' : 'history')
    toast.success(row.status === 'pending' ? '已提交评审，现有判定保持不变' : '评审已记录')
    reload()
  }
  const { data } = query
  const rows = data?.revisions ?? []
  const sections = {
    approved: rows.filter(r => r.status === 'approved' && !r.issue),
    stale: rows.filter(r => r.status === 'approved' && r.issue),
    pending: rows.filter(r => r.status === 'pending'),
    history: rows.filter(r => r.status !== 'approved' && r.status !== 'pending'),
    signals: data?.signals ?? [],
  }
  const preferred = sections.pending.length ? 'pending' : sections.stale.length ? 'stale' : 'approved'
  const selected = tab === 'stale' && !sections.stale.length ? preferred : tab ?? preferred
  return <GlassPanel className="min-w-0 space-y-4 p-5 text-xs">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="space-y-1">
        <h2 className="flex flex-wrap items-center gap-2 text-base font-semibold">
          <BookOpenCheck size={18} aria-hidden="true" />业务关系与持续学习
          <GlassBadge tone="accent">{scope.pack_slug} · {scope.environment}</GlassBadge>
        </h2>
        <p className="lg-muted">根据已审批规则核验业务，也可以用实测关系检查跨接口一致性。</p>
      </div>
      {execute && !editing && data && scope.version_id && <GlassButton size="sm" className="sm:ml-auto" aria-expanded={importing}
        onClick={() => setImporting(!importing)}>{importing ? '收起版本引入' : '从其他版本引入'}</GlassButton>}
      {execute && !editing && data && <GlassButton size="sm" variant="primary" disabled={!data.endpoints.length} onClick={() => setEditing({})}>
        <Plus size={14} aria-hidden="true" />建立业务检查
      </GlassButton>}
    </div>
    {scope.environment !== 'test' ? <p>请切换到测试环境以编辑或执行只读检查。</p>
      : query.isLoading ? <p>正在读取当前版本的知识…</p> : query.error ? <p role="alert">
        {query.error.message} <GlassButton size="sm" onClick={reload}>重试</GlassButton></p> : null}
    {data && !review && <p className="lg-muted">{execute
      ? '你可以起草或提交纠错。批准、驳回和撤销需由项目负责人或有知识管理权限的成员处理。'
      : '你在本项目是只读成员，可查看关系、任务观察和历史证据，无法修改或审批。'}</p>}
    {data && (!editing || !execute) && <>
      {data.library && <ServiceLibrary key={JSON.stringify([project, scope])} scope={scope} library={data.library} reload={reload} />}
      {execute && importing && <BusinessImport scope={scope} saved={saved} />}
      <div className="flex flex-wrap gap-2">
        {(Object.keys(tabs) as Tab[]).filter(t => t !== 'stale' || sections.stale.length).map(t => <GlassButton key={t} size="sm" aria-pressed={selected === t}
          variant={selected === t ? 'primary' : 'pill'} onClick={() => setTab(t)}>{tabs[t]} {sections[t].length}</GlassButton>)}
      </div>
      {sections.stale.length > 0 && <p role="status" className="font-medium" style={{ color: 'var(--lg-warning)' }}>
        有 {sections.stale.length} 条已批准规则的依赖发生变化，复核前相关任务无法通过。
      </p>}
      {!sections[selected].length && <p className="lg-muted">
        {!data.endpoints.length ? (onboard ? '先从补充导入添加只读接口契约。' : '请项目负责人补充只读接口契约。') : selected === 'approved' && execute ?
          '选择详情接口和需求生成草案。提交后，请有评审权限的成员核对并批准。' : '该范围暂无记录。'}
      </p>}
      {selected === 'signals' ? sections.signals.map(obs => {
        const source = rows.find(r => r.id === obs.revision && r.status === 'approved')
        return <article className="glass-sub space-y-2 break-words rounded-xl p-3" key={obs.id}>
          <p><strong>{kinds[obs.kind] || obs.kind} · {obs.count} 次</strong>　{obs.title}</p>
          <div className="flex flex-wrap items-center gap-2">
            {obs.run_ids.map(id => <HistoryLink key={id} id={id} />)}
            {obs.review_status === 'dismissed' ? '已忽略' : <>
              {execute && (source || !obs.revision) && obs.kind !== 'verified' && <GlassButton size="sm"
                onClick={() => setEditing({ source, observation: obs })}>据此起草</GlassButton>}
              {review && obs.review_status === 'pending' && <GlassButton size="sm" disabled={dismiss.isPending}
                onClick={() => dismiss.mutate(obs.id)}>忽略观察</GlassButton>}
            </>}
          </div>
        </article>
      }) : sections[selected].map(row => <BusinessReview key={row.id} row={row} scope={scope}
        impact={data.impacts[row.rule_key]} edit={() => setEditing({ source: row })} saved={saved} />)}
    </>}
    {execute && data && editing && <BusinessEditor scope={scope} data={data} editing={editing} close={() => setEditing(undefined)} saved={saved} />}
  </GlassPanel>
}
