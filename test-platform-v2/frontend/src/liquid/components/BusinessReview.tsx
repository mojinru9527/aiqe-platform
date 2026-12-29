import { useProjectActions } from '../projectAccess'
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Link } from 'react-router'
import {
  amendBusiness, checkKinds, reviewBusiness, simulateCandidate, type Binding, type Definition, type Impact, type Revision,
  type ReviewAction, type Scope,
} from '../apiBusiness'
import { GlassBadge, GlassButton } from '../primitives'
import { useLiquidStore } from '../store'
import { TextField } from './BusinessFields'

const statusText = { pending: '待评审', approved: '已批准', superseded: '已替代', revoked: '已撤销', rejected: '已驳回' }
const origins: Record<string, string> = {
  contract: '契约变更', expression: '任务新叫法', correction: '人工纠错', document: '需求更新',
  inherit: '版本引入', manual: '人工提交', rollback: '历史回滚', observation: '测试观察',
}
const actions = { approve: '批准生效', reject: '驳回', rollback: '回滚到此修订', revoke: '撤销规则' }

export function display(v: unknown) {
  if (v == null) return '—'
  return typeof v === 'object' ? JSON.stringify(v) : String(v)
}

export function HistoryLink({ id }: { id: string }) {
  const setRun = useLiquidStore(s => s.setActiveRunId)
  return <Link to="/v3/workspace" onClick={() => setRun(id)} className="underline">{id}</Link>
}

export function Relations({ rule }: { rule: Binding | Definition }) {
  return <div className="space-y-2 break-words">
    <p>按 <code>{rule.identity}</code> 确认对象身份
      {Object.entries(rule.applies ?? {}).map(([k, v]) => <code key={k}> · {k} = {display(v)}</code>)}
    </p>
    {rule.sources.map(s => <div key={s.name} className="glass-sub space-y-1 rounded-xl px-3 py-2">
      <p className="break-all"><strong>{s.name}</strong> · {s.service} {s.method || (!s.channel || s.channel === 'api' ? 'GET' : s.channel)} {s.path} {s.auth_profile}</p>
      {Object.entries(s.bindings ?? {}).map(([k, v]) => <p key={k}>参数 {k} ← {v}</p>)}
      {Object.entries(s.fixed_query ?? {}).map(([k, v]) => <p key={k}>固定查询 {k} = {v}</p>)}
      {Object.entries(s.joins ?? {}).map(([k, v]) => <p key={k}>关联 {k} = {v}</p>)}
      {Object.entries(s.filters ?? {}).map(([k, v]) => <p key={k}>筛选 {k} = {display(v)}</p>)}
      {Object.entries(s.selectors ?? {}).map(([k, v]) => <p key={k}>可见元素 {k} ← {v}</p>)}
      {s.rows && <p>数据路径 {s.rows}</p>}
      {s.collection && <p>事件标识 {s.event_id || '未指定'} · 截至时间 {s.watermark || '未指定'} ·
        游标 {s.cursor_param || '无'} / {s.next_cursor || '无'} · 总条数 {s.total || '未指定'}{s.complete ? ' · 完整集合' : ''}</p>}
    </div>)}
    {rule.checks.map(c => <p key={c.id} className="break-all"><strong>{c.label}</strong> · {c.source}{c.field && '.' + c.field}
      {' · '}{checkKinds[c.kind]} {c.kind === 'unique' ? '' : c.reference || display(c.expected)}
      {c.seconds != null && ' 起 ' + c.seconds + ' 秒内'}</p>)}
  </div>
}

function Change({ item }: { item: NonNullable<Revision['changes']>[number] }) {
  const { before, after, field } = item
  if (field === 'binding_digest') return <details className="break-all">
    <summary className="cursor-pointer">依赖已变更，查看前后摘要</summary>
    <p>原摘要 <code>{display(before)}</code></p>
    <p>新摘要 <code>{display(after)}</code></p>
  </details>
  if (field === 'sources.order' || field === 'checks.order') {
    const sequence = (v: unknown) => Array.isArray(v) ? v.join(' → ') : display(v)
    return <details className="break-all">
      <summary className="cursor-pointer">{field === 'sources.order' ? '取数顺序' : '检查顺序'}已变更</summary>
      <p>原顺序　{sequence(before)}</p>
      <p>新顺序　{sequence(after)}</p>
    </details>
  }
  const object = after ?? before
  if (/^(sources|checks)\.[^.]+$/.test(field) && object && typeof object === 'object') {
    const value = object as Record<string, unknown>
    return <details className="break-all">
      <summary className="cursor-pointer">
        {before == null ? '新增' : '移除'}{field.startsWith('sources.') ? '来源' : '检查'}　{String(value.path || value.label || field)}
      </summary>
      <code>{display(value)}</code>
    </details>
  }
  return <p className="break-all"><code>{field}</code>　<del>{display(before)}</del> → <strong>{display(after)}</strong></p>
}

export function Correction({ scope, revision, run, saved }: {
  scope: Scope; revision: string; run?: string; saved?: (v: Revision) => void
}) {
  const { execute } = useProjectActions()
  const [text, setText] = useState('')
  const send = useMutation({
    mutationFn: () => amendBusiness({ ...scope, revision_id: revision, run_id: run, text }),
    onSuccess: row => { setText(''); saved?.(row) },
  })
  if (!execute) return null
  return <div className="space-y-1">
    <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
      <TextField label="规则纠错" value={text} onChange={setText} placeholder="增加别名 还书退押，或 时限改为45秒" />
      <GlassButton size="sm" disabled={send.isPending || text.trim().length < 2} onClick={() => send.mutate()}>提交纠错</GlassButton>
    </div>
    <p className="lg-muted text-xs">追加跨来源核对可写“库存回补还应等于 order.returned”。请使用已有的单值检查名和另一来源的字段，审批后才会参与测试。</p>
    {send.error && <p role="alert">{send.error.message}</p>}
    {send.data && <p role="status">候选{statusText[send.data.status]} · <Link className="underline" to="/v3/knowledge">查看项目知识库</Link></p>}
  </div>
}

export function BusinessReview({ row, scope, impact, edit, saved }: {
  row: Revision; scope: Scope; impact?: Impact; edit: () => void; saved: (row: Revision) => void
}) {
  const { execute, review } = useProjectActions()
  const trial = useMutation({ mutationFn: () => simulateCandidate(row.id, scope) })
  const [note, setNote] = useState('')
  const [action, setAction] = useState<ReviewAction>()
  const save = useMutation({
    mutationFn: (decision: ReviewAction) => reviewBusiness(row.id, { ...scope, action: decision, note }),
    onSuccess: changed => { setAction(undefined); saved(changed) },
  })
  const p = row.provenance
  const choices: ReviewAction[] = row.status === 'pending' ? ['approve', 'reject']
    : row.status === 'approved' ? ['revoke'] : row.status === 'superseded' ? ['rollback'] : []
  return <article className="min-w-0 space-y-3 break-words rounded-2xl p-3" style={{ background: 'var(--lg-surface-subtle)' }}>
    <header className="flex flex-wrap items-center gap-2">
      <GlassBadge tone={row.issue ? 'danger' : row.status === 'approved' ? 'success' : 'neutral'}>
        {row.issue ? '需复核' : statusText[row.status]}
      </GlassBadge>
      <strong className="text-sm">{row.title}</strong>
      <span className="lg-muted">{origins[p.origin] || p.origin} · {row.author} · {row.id.slice(0, 8)}</span>
      {execute && (row.status === 'approved' || row.status === 'pending') &&
        <GlassButton className="sm:ml-auto" size="sm" onClick={edit}>编辑草案</GlassButton>}
    </header>
    {row.issue && <p role="alert">{row.issue}</p>}
    <p>自然语言叫法 · {row.definition.aliases.join('、')}　{row.definition.subject_label} {row.definition.subject_prefix}</p>
    {p.source_revision && <p>来源版本 · {p.source_version_code}　原修订 · {p.source_revision}</p>}
    {p.text && <p>变更依据 · {p.text}</p>}
    {p.run_id?.startsWith('run-') && <p>来自任务 <HistoryLink id={p.run_id} /></p>}
    {p.paths?.map(path => <p key={path}>契约变化 · {path}</p>)}
    {p.bridges?.map(link => <section className="glass-sub space-y-1 rounded-xl p-3" key={link.target + link.removed}>
      <strong>关联路径变更</strong>
      <p>{link.target} 已移除 {link.removed}。使用 {link.upstream} 查询 {link.path}，核验归属后用 {link.key} 关联 {link.target}。</p>
      <p>请复核中间记录的唯一性、授权和关联键。旧证据不能证明新路径有效。</p>
    </section>)}
    {row.changes?.map(c => <Change key={c.field} item={c} />)}
    <details open={row.status === 'pending' || undefined} className="space-y-2">
      <summary className="cursor-pointer font-semibold">复核 {row.definition.sources.length} 个数据来源和 {row.definition.checks.length} 条断言</summary>
      {row.definition.rationale && <p className="whitespace-pre-wrap">{row.definition.rationale}</p>}
      {row.definition.lines && <p>按 {row.definition.lines} 明细逐行核对，行号 {row.definition.line_key}</p>}
      <Relations rule={row.definition} />
      <p className="lg-muted break-all">修订 {row.id} · 上一版 {row.parent_id || '无'} · 关系 {row.edge_ids.join('、') || '未发布'}</p>
      {row.definition.document_ids?.length ? <p className="lg-muted break-all">需求 {row.definition.document_ids.join('、')}</p> : null}
      {row.reviewer && <p>评审人 {row.reviewer}　{row.review_note}</p>}
    </details>
    <details className="space-y-2">
      <summary className="cursor-pointer">影响范围 · {impact?.run_count ?? 0} 次任务 · {impact?.suite_ids.length ?? 0} 个固化套件</summary>
      <p>发布变更后，旧报告保留原判定，旧套件须重新验证。已放行版本将重新进入测试。</p>
      <div className="flex flex-wrap gap-2">{impact?.run_ids.map(id => <HistoryLink key={id} id={id} />)}</div>
      <p>{impact?.suite_ids.join('、')}</p>
    </details>
    {row.status === 'pending' && row.parent_id && !row.issue && !!impact?.run_count && <>
      <GlassButton size="sm" onClick={() => trial.mutate()} disabled={trial.isPending}>
        {trial.isPending ? '正在试算…' : '用历史证据试算候选'}
      </GlassButton>
      {trial.error && <p role="alert">{trial.error.message}</p>}
      {trial.data && <div className="space-y-2" aria-live="polite">
        <p>试算最近 {trial.data.items.length} / {trial.data.total} 次任务，缺证 {trial.data.unavailable} 次。不会修改原报告或放行状态。</p>
        {trial.data.items.length > trial.data.unavailable ? <>
          <p className="font-semibold">候选与当前规则相比，判定变化 {trial.data.flipped} 次。</p>
          <p className="lg-muted">与原报告相比变化 {trial.data.historical_flipped} 次，包含此前修订的影响。当前修订 {trial.data.baseline.slice(0, 8)}</p>
        </> : <p className="font-semibold">没有可用于比较的历史证据，需按新规则重新取数。</p>}
        <div className="max-h-64 space-y-2 overflow-y-auto" tabIndex={0} role="region" aria-label="试算明细">
        {trial.data.items.map(item => <div key={item.run_id} className="glass-sub rounded-xl p-2">
          <HistoryLink id={item.run_id} />　{item.reason || <>原报告 {item.original} · 当前 {item.before} → 候选 {item.after}</>}
          {item.changes?.map(c => <p key={c.check_id} className="break-all">
            {c.check_id} · {c.before || '新增'} → {c.after || '移除'}　预期 {display(c.expected)}，实测 {display(c.actual)}
          </p>)}
        </div>)}
        </div>
      </div>}
    </>}
    {row.status === 'approved' && !row.issue && <Correction scope={scope} revision={row.id} saved={saved} />}
    {review && !action && <div className="flex flex-wrap gap-2">
      {choices.map(k => <GlassButton key={k} size="sm" disabled={k === 'approve' && !!row.issue}
        variant={k === 'approve' ? 'primary' : 'pill'} onClick={() => setAction(k)}>{actions[k]}</GlassButton>)}
    </div>}
    {review && action && <div className="space-y-2">
      <TextField label="评审意见（可选）" value={note} onChange={setNote} />
      <div className="flex flex-wrap gap-2">
        <GlassButton size="sm" variant={action === 'approve' ? 'primary' : 'danger'} disabled={save.isPending}
          onClick={() => save.mutate(action)}>确认{actions[action]}</GlassButton>
        <GlassButton size="sm" disabled={save.isPending} onClick={() => setAction(undefined)}>返回</GlassButton>
      </div>
      {save.error && <p role="alert">{save.error.message}</p>}
    </div>}
  </article>
}
