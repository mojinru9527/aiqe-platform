import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { browseLibrary, importLibrary, sampleLibrary, type ContractLibrary, type Scope } from '../apiBusiness'
import { useProjectActions } from '../projectAccess'
import { GlassButton } from '../primitives'

const control = 'glass-sub rounded-lg px-3 py-2 min-w-0'
type Props = { scope: Scope; library: ContractLibrary; reload: () => void }

function Discovery({ data }: { data: NonNullable<ContractLibrary['discovery']> }) {
  if (data.issue) return <p role="alert">{data.issue}</p>
  return <section className="space-y-2 break-words" aria-label="业务逻辑发现">
    <h4 className="font-medium">业务逻辑发现</h4>
    <p>源码匹配 {data.hints} 个操作 · 历史异常 {data.faults} 类 · 排除 {data.rejected} 条不完整或不一致的轨迹</p>
    {!!data.streams && <p>已配置 {data.streams} 个日志来源 · 仅按请求追踪与时间窗口关联</p>}
    {!!data.corrections?.length && <section aria-label="纠错与日志" className="space-y-2">
      <h5 className="font-medium">纠错与日志</h5>
      {data.corrections.map((c, i) => <article key={c.label + i} className="glass-sub rounded-xl p-3">
        <strong>{c.label}</strong>
        {c.code && <p>最近业务错误 {c.code} · 当前连续 {c.repeat} 次</p>}
        {c.errors.length > 0 && <p>已匹配失败请求日志 · {c.errors.join('、')}</p>}
        {c.recovery && <p>已增加身份对照 · 连续两轮通过后解除</p>}
        {c.suspended && <p>旧结构已暂停 · 等待两轮独立复验</p>}
        {!!c.revision && <p>已校正响应结构 {c.revision} 次</p>}
      </article>)}
    </section>}
    {data.sandbox?.map(name => <article key={name} className="glass-sub rounded-xl p-3">
      <strong>交易沙箱 · {name}</strong>
      <p>在独立数据库中操作测试资金与库存，不向交易服务发送请求。</p>
      <p>{data.scenarios?.join('、')}</p>
      <p>试试「请在交易沙箱验证{name}发放失败后补偿」</p>
    </article>)}
    {!!data.reads?.length && <p>可只读核对 · {data.reads.join('、')}</p>}
    {data.candidates?.map(item => <article className="glass-sub rounded-xl p-3" key={item.name}>
      <strong>源码候选 · {item.name}</strong>
      <p>关联读取 · {item.targets.join('、')}</p>
      <p>可能的分支 · {item.outcomes.join('、')}</p>
      <p>试试「请只读核对{item.name}关联流程」。此检查不验证交易已发生。</p>
    </article>)}
    {data.learned?.map(item => <article className="glass-sub rounded-xl p-3" key={item.label + item.patterns.join(',')}>
      <strong>{item.confirmed ? '实测结构 · 已启用复查' : '实测结构 · 等待再次验证'}</strong>
      {item.patterns.map(pattern => <p key={pattern}>{pattern}</p>)}
    </article>)}
    {data.machines?.map((item, i) => <article className="glass-sub rounded-xl p-3" key={item.name + i}>
      <strong>{item.name} · {item.conflict ? '转换冲突' : item.confirmed ? '完整轨迹已印证' : '样本不足'}</strong>
      <p>{item.states.join(' → ')} · {item.support} 个独立对象</p>
      {item.confirmed && <p>离线复盘示例「请复盘{item.name}从{item.states[0]}到{item.states[item.states.length - 1]}」</p>}
    </article>)}
  </section>
}

function Catalog({ scope, library }: Props) {
  const [service, select] = useState(library.primary || '')
  const [filter, setFilter] = useState('')
  const [query, search] = useState('')
  const [offset, page] = useState(0)
  const params = { ...scope, service, query, offset }
  const list = useQuery({
    queryKey: ['service-operations', library.services.map(s => s.digest), params],
    queryFn: () => browseLibrary(params),
    enabled: !!service,
  })
  return <div className="space-y-2">
    <form className="flex flex-wrap gap-2" onSubmit={e => { e.preventDefault(); page(0); search(filter) }}>
      <select className={control} aria-label="浏览服务" value={service}
        onChange={e => { select(e.target.value); page(0); search(''); setFilter('') }}>
        {library.services.map(s => <option key={s.name} value={s.name}>{s.name} · {s.operations} 个操作 · {s.fields} 个字段 · {s.inputs} 个关联线索</option>)}
      </select>
      <input className={control} aria-label="搜索接口和字段" placeholder="路径、操作、参数或字段含义" value={filter} onChange={e => setFilter(e.target.value)} />
      <button className={control}>查询契约</button>
    </form>
    <p>{service === library.primary ? '当前测试入口' : '仅索引，不向当前入口发送请求'} · {list.data?.total ?? 0} 个匹配操作</p>
    {list.error && <p role="alert">{list.error.message}</p>}
    <div className="max-h-64 space-y-1 overflow-auto">
      {list.data?.items.map(op => <details className="glass-sub rounded-lg p-2 break-all" key={op.method + op.path}>
        <summary className="cursor-pointer">{op.method} {op.path} · {op.summary} {op.quarantined && ' · 路径异常，已隔离'}</summary>
        {op.candidate_inputs?.map((hint, i) => <div key={i} className="space-y-1 py-1">
          <strong>{hint.parameter} · {hint.ambiguous ? '含义有歧义' : hint.meaning || '含义待证实'} · {hint.count} 个同名同类型候选字段</strong>
          {hint.examples.map((src, j) => <p key={j}>{src.service} · GET {src.path} · {src.field}</p>)}
          <p className="lg-muted">仅供定位，不是已验证关系。最多显示三个来源。</p>
        </div>)}
        {op.params?.map(p => <div key={p.in + p.name}>参数 · {p.name} {p.in} {p.required && '必填'}</div>)}
        {([['请求', op.request_fields], ['响应', op.fields]] as const).map(([side, fields]) =>
          fields?.map((f, i) => <div key={side + i}>{side} · {f.path} · {f.type} {f.description}</div>))}
      </details>)}
    </div>
    <div className="flex items-center gap-2">
      <GlassButton size="sm" disabled={!offset} onClick={() => page(offset - 20)}>上一页契约</GlassButton>
      第 {offset / 20 + 1} 页
      <GlassButton size="sm" disabled={offset + 20 >= (list.data?.total ?? 0)} onClick={() => page(offset + 20)}>下一页契约</GlassButton>
    </div>
  </div>
}

function References({ items }: { items: NonNullable<ContractLibrary['references']> }) {
  const [query, search] = useState('')
  const hits = items.filter(r => (r.service + ' ' + r.method + ' ' + r.path).toLowerCase().includes(query.trim().toLowerCase()))
  const observed = items.filter(r => r.source === 'observed').length
  return <details className="space-y-2">
    <summary className="cursor-pointer">契约外线索 · {items.length} 条 · 请求观测 {observed} 条 · 客户端引用 {items.length - observed} 条</summary>
    <p>仅供定位，不能采样或执行。问号表示请求方法未知。</p>
    <input className={control} aria-label="搜索契约外线索" placeholder="服务名、方法或路径" value={query} onChange={e => search(e.target.value)} />
    <p>{hits.length} 个匹配项，最多显示 50 项</p>
    <div className="max-h-56 overflow-auto">
      {hits.slice(0, 50).map((r, i) => <p className="break-all" key={i}>
        {r.source === 'observed' ? '请求观测' : '客户端引用'} · {r.service} · {r.method} {r.path}
      </p>)}
    </div>
  </details>
}

export function ServiceLibrary(props: Props) {
  const { scope, library, reload } = props
  const { review, onboard, private_targets: manage } = useProjectActions()
  const [files, setFiles] = useState<File[]>([])
  const [primary, choose] = useState('')
  const [paths, select] = useState<string[]>([])
  const [filter, search] = useState('')
  const [extend, setExtend] = useState(true)
  const [clear, setConfirmClear] = useState(false)
  const upload = useMutation({
    mutationFn: async () => {
      const names = new Set(files.map(f => f.name))
      if (names.size !== files.length || files.length > 25 || files.reduce((s, f) => s + f.size, 0) > 5000000) {
        throw new Error('请选择不重名的文件，最多 25 份，合计不超过 5 MB')
      }
      const docs = await Promise.all(files.map(async f => [f.name, await f.text()]))
      return importLibrary({ ...scope, files: Object.fromEntries(docs), primary })
    },
    onSuccess: () => { select([]); setConfirmClear(false); sample.reset(); reload() },
  })
  const sample = useMutation({
    mutationFn: (selected: string[]) => sampleLibrary({ ...scope, paths: selected, generation: library.generation!, extend: selected.length > 0 && extend }),
    onSuccess: () => { setConfirmClear(false); reload() },
  })
  const busy = upload.isPending || sample.isPending
  const total = library.services.reduce((n, s) => n + s.operations, 0)
  const quarantined = library.services.reduce((n, s) => n + s.quarantine, 0)
  return <details className="glass-sub rounded-xl p-3 space-y-3">
    <summary className="cursor-pointer font-semibold">服务契约与自主学习 · {library.services.length} 个服务 · {total} 个操作 · {library.links.length} 条实测关系</summary>
    {review && onboard && <fieldset className="space-y-2" disabled={busy}>
      <p>选择完整的 OpenAPI 或 Swagger JSON 文件集，可附带引用清单 JSON。导入会替换当前版本的服务索引，主契约变化会清除旧采样关系。其他服务仅用于检索。</p>
      <div className="flex flex-wrap items-center gap-2">
        <input type="file" multiple accept=".json" className="max-w-full" aria-label="服务契约文件" onChange={e => {
          const docs = Array.from(e.target.files || [])
          setFiles(docs); choose(docs.length === 1 ? docs[0].name : '')
        }} />
        <select aria-label="测试入口对应服务" value={primary} onChange={e => choose(e.target.value)} className={control}>
          <option value="">选择测试入口对应服务</option>
          {files.map((f, i) => <option key={i} value={f.name}>{f.name}</option>)}
        </select>
        <GlassButton size="sm" disabled={!primary || busy} onClick={() => upload.mutate()}>{upload.isPending ? '解析中…' : '导入整组契约'}</GlassButton>
      </div>
      {upload.error && <p role="alert">{upload.error.message}</p>}
    </fieldset>}
    {!!total && <>
      <p>当前测试入口 · {library.primary}　已隔离 {quarantined} 条异常路径</p>
      {!!library.flow_candidates?.length && <details className="space-y-2">
        <summary className="cursor-pointer font-semibold">自动发现的流程候选 · {library.flow_candidates.length} 条</summary>
        <p>来自契约和已验证的列表关系。候选仅供核对，执行范围以服务端授权为准。</p>
        {library.flow_candidates.map(item => <article key={item.service + item.method + item.listing} className="glass-sub rounded-xl p-3 space-y-1 break-all">
          <strong>{item.kind} · {item.service}</strong>
          <p>{item.match ? item.match.root + ' → ' + item.match.detail + ' · ' + item.match.source_key + ' → ' + item.match.listing_key
            : item.ambiguous ? '多条关系有歧义，需补充证据' : '缺少可复用的列表与详情关系'}</p>
          <p>候选操作 {item.action} · {item.parameters.join('、')} · 返回 {item.state}</p>
          <p>回读 {item.method} {item.listing}</p>
        </article>)}
      </details>}
      {library.discovery && <Discovery data={library.discovery} />}
      {!!library.journeys?.length && <section className="space-y-2" aria-label="跨服务流程">
        <h4 className="font-semibold">跨服务流程与账号隔离</h4>
        <p>仅使用已授权的测试账号。写入前检查原状态，完成后核验回滚、对照账号和会话失效。两个独立对象交叉验证字段后，后续流程自动复用。</p>
        {library.journeys.some(flow => flow.witnesses?.length) && <p>可单独核对关联服务，例如「请跨服务只读查询{library.journeys.find(flow => flow.witnesses?.length)?.witnesses?.join('、')}」</p>}
        {library.journeys.map(flow => <article className="glass-sub rounded-xl p-3 space-y-1 break-all" key={flow.label}>
          <strong>{flow.label} · {flow.issue || (flow.support + ' 个独立对象')}</strong>
          {!flow.issue && <>
            <p>{flow.services?.join(' · ')}</p>
            <p>{flow.discovered && '契约自动发现 · '}{flow.query_only ? '仅查询' : '候选 ' + flow.catalog + ' → 鉴权回读'} {flow.listing} {flow.listing_key && '· 业务键 ' + flow.listing_key}</p>
            {!flow.query_only && flow.transitions !== undefined && <p>状态机 · {flow.drift ? '状态冲突，暂停写入' : flow.confirmed ? '已验证并复用' : '采集中'} · {flow.transitions} 个独立对象
              {!!flow.transitions && ' · 未加入 → 已加入 → 已恢复'}</p>}
            {!!flow.neighbors?.length && <p>写入时自动复查 · {flow.neighbors.join('、')} 的两账号集合保持不变</p>}
            {flow.last_code && <p role="alert">上次业务状态 {flow.last_code} · 缺少成功回读证据，未增加样本</p>}
            {flow.ownership && <p>已学习账号与记录的归属关系，写入后自动切换账号复查</p>}
            {!!flow.witnesses?.length && <p>关联服务检查 · {flow.witnesses.join("、")}</p>}
            {!flow.query_only && <p>复用字段 · {flow.active?.join('、') || '尚无'}　待验证 · {flow.candidates?.filter(x => !flow.active?.includes(x)).join('、') || '无'}</p>}
            {!!flow.conflicts?.length && <p role="alert">出现过差异 · {flow.conflicts.join('、')}</p>}
            <p>试问「请跨服务只读查询{flow.label}」{!flow.query_only && !flow.drift && '或「请跨服务测试' + flow.label + '，写入并回滚」'}</p>
          </>}
        </article>)}
      </section>}
      <Catalog key={[library.primary, ...library.services.map(s => s.digest)].join()} {...props} />
      {!!library.references?.length && <References items={library.references} />}
      {review && manage && <details className="space-y-2">
        <summary className="cursor-pointer font-semibold">授权只读采样与关系发现</summary>
        <p>仅勾选已确认无副作用的公开 GET 列表和详情。每次最多选择 20 项、发出 36 次请求。系统自行选择样本、推断归属和对照字段。</p>
        <label className="flex gap-2"><input type="checkbox" checked={extend} disabled={busy} onChange={e => setExtend(e.target.checked)} />
          保留本批之外的已授权关系，取消勾选将撤销本批之外的关系</label>
        <input aria-label="筛选可采样接口" className={control} value={filter} onChange={e => search(e.target.value)} placeholder="按路径筛选" />
        <div className="max-h-56 overflow-auto space-y-1">
          {library.eligible?.filter(p => p.includes(filter)).map(p => <label key={p} className="flex items-center gap-2 break-all">
            <input type="checkbox" checked={paths.includes(p)} disabled={busy} onChange={e => select(e.target.checked ? [...paths, p] : paths.filter(x => x !== p))} />
            {p}
          </label>)}
        </div>
        <GlassButton size="sm" variant="primary" disabled={busy || !paths.length || paths.length > 20}
          onClick={() => sample.mutate(paths)}>{sample.isPending ? '正在交叉验证…' : '开始学习'} · {paths.length}</GlassButton>
        {!!library.links.length && <GlassButton size="sm" disabled={busy} onClick={() => clear ? sample.mutate([]) : setConfirmClear(true)}>{clear ? '确认撤销全部采样关系' : '撤销采样关系'}</GlassButton>}
        {sample.error && <p role="alert">{sample.error.message}</p>}
        {sample.data?.requests != null && <p role="status">完成 {sample.data.requests} 次读取，发现 {sample.data.links.length} 条关系</p>}
        {!!sample.data?.errors?.length && <details><summary>未证实的候选 · {sample.data.errors.length}</summary>
          {sample.data.errors.map((e, i) => <p key={i}>{e.path} · {e.rows} · {e.reason}</p>)}</details>}
      </details>}
      {!!library.links.length && <p>以下关系仅用于明确提出的跨接口一致性检查。附加字段需在新对象上得到印证，不会替代已审批的发布规则。</p>}
      {library.links.map(link => <article key={link.id} className="rounded-lg border border-current/10 p-3 space-y-1 break-all">
        {link.suspended && <p role="alert">本次未能复现已学关系，整组核对已暂停</p>}
        <strong>{link.title} · {link.support} 个样本 · {link.verified_runs} 次复核通过 · {link.conflicts} 次差异 · {link.blocked} 次缺证</strong>
        <p>{link.root} 的 {link.foreign} → {link.lookup} 的 {link.param}，用 {link.owner} 回查归属</p>
        {link.fields.map((f, i) => <p key={f.field}>{i < link.active ? '参与核对' : link.disputed ? '存在分歧' : '等待新对象验证'} · {f.reference} ↔ {f.field}</p>)}
        <p className="lg-muted">试问「请核对{link.title}编号 &lt;{link.identity}&gt; 跨接口一致性」</p>
      </article>)}
    </>}
  </details>
}
