import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { toast } from 'sonner'
import {
  submitBusiness, suggestBusiness, type BusinessData, type Definition, type Observation, type Revision, type Scope,
} from '../apiBusiness'
import { GlassBadge, GlassButton } from '../primitives'
import { grid, input, Mapping, sourceFields, TextField, Toggle } from './BusinessFields'
import { bindingIssues, BusinessSources, Operations } from './BusinessSources'
import { BusinessChecks } from './BusinessChecks'

export type EditorState = { source?: Revision; observation?: Observation }
type Props = {
  scope: Scope; data: BusinessData; editing: EditorState; close: () => void; saved: (row: Revision) => void
}
const terms = (v: string) => [...new Set(v.split(/[,，、;；\n]+/).map(s => s.trim()).filter(Boolean))]

function Documents({ data, selected, select }: { data: BusinessData; selected: string[]; select: (keys: string[]) => void }) {
  const [filter, setFilter] = useState('')
  const docs = data.documents.filter(d => selected.includes(d.id) || (d.title + d.detail).toLowerCase().includes(filter.toLowerCase()))
  if (!data.documents.length) return null
  return <details className="space-y-2">
    <summary className="cursor-pointer font-semibold">关联需求依据（已选 {selected.length} / {data.documents.length}）</summary>
    <TextField label="筛选已导入需求" value={filter} onChange={setFilter} />
    <div className="max-h-52 space-y-1 overflow-y-auto">
      {docs.map(d => <div key={d.id}>
        <Toggle label={d.title} value={selected.includes(d.id)} onChange={x => select(x ? [...selected, d.id] : selected.filter(id => id !== d.id))} />
        {d.title !== d.detail && <p className="lg-muted ml-5 break-words">{d.detail}</p>}
      </div>)}
    </div>
  </details>
}

export function BusinessEditor({ scope, data, editing, close, saved }: Props) {
  const { source, observation } = editing
  const original = source?.definition
  const [draft, setDraft] = useState<Definition | undefined>(original)
  const hinted = observation?.endpoint
  const [root, setRoot] = useState(data.endpoints.some(ep => ep.path === hinted) ? hinted ?? '' : '')
  const [title, setTitle] = useState(original?.title ?? '')
  const [alias, setAlias] = useState(original?.aliases.join('、') ?? '')
  const [label, setLabel] = useState(original?.subject_label ?? '')
  const [prefix, setPrefix] = useState(original?.subject_prefix ?? '')
  const [text, setText] = useState(original?.rationale ?? (hinted ? '' : observation?.title ?? ''))
  const [documents, setDocuments] = useState<string[]>(original?.document_ids ?? (observation?.document_id ? [observation.document_id] : []))
  const [model, setModel] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const aliases = terms(alias)
  const canStart = title.trim() && label.trim() && aliases.length && aliases.every(v => v.length >= 2)
  const parent = data.revisions.find(r => r.rule_key === draft?.rule_key && r.status === 'approved')
  const [base, setBase] = useState<string | null>(source?.status === 'approved' ? source.id : source?.parent_id ?? null)
  const stale = !!draft && (parent?.id ?? null) !== base
  const generate = useMutation({
    mutationFn: () => suggestBusiness({ ...scope, root, title, aliases, label, prefix, text, document_ids: documents, use_model: model }),
    onSuccess: result => {
      setBase(data.revisions.find(r => r.rule_key === result.draft.rule_key && r.status === 'approved')?.id ?? null)
      setDraft(result.draft)
      setAlias(result.draft.aliases.join('、'))
      setConfirmed(false)
    },
  })
  const submit = useMutation({
    mutationFn: () => submitBusiness({
      ...scope, definition: { ...draft!, title, aliases, subject_label: label, subject_prefix: prefix,
        document_ids: documents, rationale: text.trim().slice(0, 1500) || draft?.rationale || '' },
      parent_id: base ?? undefined, signal_id: observation?.id,
    }),
    onSuccess: row => {
      if (row.status === 'pending') saved(row)
      else toast.info(row.status === 'approved' ? '内容与生效规则一致' : '该候选已处理，请核对历史后修改')
    },
  })
  const patch = (p: Partial<Definition>) => { setDraft({ ...draft!, ...p }); setConfirmed(false) }
  const busy = generate.isPending || submit.isPending
  const missing = draft ? bindingIssues(draft, data.endpoints) : []
  const fields = draft?.sources[0] ? sourceFields(draft.sources[0], data.endpoints) : []
  return <section className="space-y-4" aria-label="业务规则编辑">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h3 className="text-sm font-semibold">{source ? '修订业务规则' : '从需求建立业务检查'}</h3>
      <GlassButton size="sm" disabled={busy} onClick={close}>取消编辑</GlassButton>
    </div>
    <fieldset disabled={busy} className="min-w-0 space-y-3" onChange={() => setConfirmed(false)}>
      <div className={grid}>
        <TextField label="业务规则名称" value={title} onChange={setTitle} placeholder="如 归还后退还押金" />
        <TextField label="业务对象" value={label} onChange={setLabel} placeholder="如 借阅单" />
        <TextField label="编号前缀（可选）" value={prefix} onChange={setPrefix} placeholder="如 L-" />
      </div>
      <TextField label="自然语言叫法" value={alias} onChange={setAlias} placeholder="每个叫法至少两个字，用顿号分隔，如 归还核验、还书退押" />
      <label className="block space-y-1">
        <span className="lg-muted">业务要求与预期依据</span>
        <textarea className={input} rows={3} value={text} maxLength={draft ? 1500 : 6000} onChange={e => setText(e.target.value)}
          placeholder="写明对象状态、关联键、记录类型、数值关系和时限，或选取已导入需求" />
      </label>
      <Documents data={data} selected={documents} select={setDocuments} />
      {!draft && <>
        <Operations label="主对象详情接口" endpoints={data.endpoints} value={root} onChange={setRoot} />
        <Toggle label="使用项目模型辅助匹配字段（将发送选中的需求和契约）" value={model} onChange={setModel} />
        <GlassButton variant="primary" disabled={!canStart || !root} onClick={() => generate.mutate()}>
          {generate.isPending ? '正在分析需求…' : '生成检查草案'}
        </GlassButton>
      </>}
    </fieldset>
    {generate.error && <p role="alert">{generate.error.message}</p>}
    {draft && <>
      <div className="flex flex-wrap items-center gap-2">
        <GlassBadge tone="accent">{source ? '人工修订' : generate.data?.mode === 'model' ? '模型草案' : '契约草案'}</GlassBadge>
        <span>{draft.sources.length} 个来源 · {draft.checks.length} 条断言</span>
        {!source && <GlassButton size="sm" disabled={busy} onClick={() => { setDraft(undefined); setConfirmed(false) }}>重新选取接口</GlassButton>}
      </div>
      {generate.data?.notes.map((n, i) => <p className="lg-muted" key={i}>{n}</p>)}
      <div className={grid}>
        <TextField label="对象编号字段" value={draft.identity} options={fields} onChange={identity => patch({ identity })} />
        <TextField label="明细数组（可选）" value={draft.lines} options={fields} onChange={v => patch({ lines: v || null })} />
        {draft.lines && <TextField label="唯一行号字段" value={draft.line_key} onChange={v => patch({ line_key: v || null })} />}
      </div>
      <Mapping title="适用条件" values={draft.applies} keys={fields} typed onChange={applies => patch({ applies })} />
      <h4 className="text-sm font-semibold">数据来源与业务关系</h4>
      <p className="lg-muted">用 $subject 引用本次编号，用 来源.字段 引用关联值。每个来源都要能识别同一业务对象。</p>
      {missing.length > 0 && <div role="alert" className="space-y-1 [overflow-wrap:anywhere]">
        <strong>请先补齐业务关联</strong>
        {missing.map(message => <p key={message}>{message}</p>)}
        <p>如需中间凭证，先关联对应查询并上移至使用它的来源之前，再绑定请求参数和响应中的关联键。</p>
      </div>}
      <BusinessSources draft={draft} data={data} onChange={sources => patch({ sources })} />
      <h4 className="text-sm font-semibold">业务断言</h4>
      <BusinessChecks draft={draft} endpoints={data.endpoints} onChange={checks => patch({ checks })} />
      {stale && <p role="alert">编辑期间生效规则已变化，请取消编辑并从最新修订重新核对。</p>}
      {parent && !stale && <p>基于当前修订 {parent.id.slice(0, 8)}。批准后会替代该修订。</p>}
      <Toggle label="已逐项核对身份、适用条件、关联键和断言，提交人工评审" value={confirmed} onChange={setConfirmed} />
      {submit.error && <p role="alert" className="break-words">{submit.error.message}</p>}
      <GlassButton variant="primary" disabled={busy || stale || !!missing.length || !canStart || !draft.identity || !draft.checks.length || !confirmed}
        onClick={() => submit.mutate()}>提交待审规则</GlassButton>
    </>}
  </section>
}
