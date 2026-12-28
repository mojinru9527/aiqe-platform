import type { BusinessData, Definition, Links, Operation, Source } from '../apiBusiness'
import { GlassButton } from '../primitives'
import { Choice, grid, Mapping, references, sourceFields, TextField, Toggle } from './BusinessFields'

export function Operations({ endpoints, value, onChange, label }: {
  endpoints: Operation[]; value: string; onChange: (v: string) => void; label: string
}) {
  return <Choice label={label} value={value} onChange={onChange}>
    <option value="">选择 GET 接口</option>
    {endpoints.map(e => <option key={e.path} value={e.path}>{e.path} · {e.summary}{e.auth_required ? ' · 需认证' : ''}</option>)}
  </Choice>
}

export function bindingIssues(draft: Definition, endpoints: Operation[]) {
  const issues: string[] = []
  const available = new Set<string>(draft.lines ? ['line'] : [])
  for (const [i, src] of draft.sources.entries()) {
    if (src.channel == null || src.channel === 'api') {
      const required = endpoints.find(e => e.path === src.path)?.params?.filter(p => p.required || p.in === 'path') ?? []
      for (const p of required) {
        if (p.name !== src.cursor_param && !(p.name in (src.bindings ?? {})) && !src.fixed_query?.[p.name]) {
          issues.push(src.name + ' 缺少请求参数 ' + p.name)
        }
      }
    }
    for (const [key, value] of Object.entries(src.fixed_query ?? {})) {
      if (!endpoints.find(e => e.path === src.path)?.params?.some(p => p.in === 'query' && p.name === key) || !/^[a-zA-Z0-9_-]{1,40}$/.test(value)) issues.push(src.name + ' 的固定查询参数无效')
      if (key === src.cursor_param || key in (src.bindings ?? {})) issues.push(src.name + ' 重复设置参数 ' + key)
    }
    if (src.rows?.includes('[]') && !src.collection) issues.push(src.name + ' 分组明细需勾选集合')
    if (i && !Object.keys(src.joins ?? {}).length) issues.push(src.name + ' 需要关联键确认归属')
    for (const [key, ref] of [...Object.entries(src.bindings ?? {}), ...Object.entries(src.joins ?? {})]) {
      if (!ref.trim()) issues.push(src.name + ' 的 ' + key + ' 尚未绑定上游来源')
      else if (ref !== '$subject' && !available.has(ref.split('.')[0])) {
        issues.push(src.name + ' 引用 ' + ref + ' 前需先配置并读取对应来源')
      }
    }
    available.add(src.name)
  }
  return [...new Set(issues)]
}

export function BusinessSources({ data, draft, onChange }: {
  data: BusinessData; draft: Definition; onChange: (sources: Source[]) => void
}) {
  const { sources } = draft
  const { endpoints, roles } = data
  const move = (index: number, direction: number) => {
    const next = sources.slice()
    const [source] = next.splice(index, 1)
    next.splice(index + direction, 0, source)
    onChange(next)
  }
  const add = (channel: 'api' | 'web') => {
    let n = sources.length
    while (sources.some(s => s.name === 'related_' + n)) n++
    onChange([...sources, { name: 'related_' + n, path: '', channel }])
  }
  return <div className="space-y-3">
    {sources.map((src, i) => {
      const api = (src.channel ?? 'api') === 'api'
      const fields = sourceFields(src, endpoints)
      const refs = references(sources.slice(0, i), endpoints, draft.lines)
      const op = endpoints.find(e => e.path === src.path)
      const top = op?.fields?.filter(f => !f.path.includes('[]') || (f.type === 'array' && f.path.split('[]').length === 2)).map(f => f.path)
      const params = api ? op?.params?.map(p => p.name) :
        Array.from(src.path.matchAll(/\{([^}]+)\}/g), match => match[1])
      const patch = (p: Partial<Source>) => onChange(sources.map((s, k) => k === i ? { ...s, ...p } : s))
      const unresolved = [...Object.values(src.bindings ?? {}), ...Object.values(src.joins ?? {})].some(v => !v.trim())
      return <details key={src.path ? src.name + ':' + src.path : i} className="glass-sub space-y-3 rounded-xl p-3" open={!src.path || unresolved || undefined}>
        <summary className="cursor-pointer break-all font-semibold">
          {i === 0 ? '详情' : '关联 ' + i} · {src.name} · {api ? 'GET' : src.channel} {src.path}
          {Object.entries(src.joins ?? {}).map(([field, val]) => <span className="lg-muted ml-2" key={field}>{field} = {val || '待绑定'}</span>)}
        </summary>
        <div className={grid}>
          <TextField label="来源标识" readOnly={Boolean(src.path)} value={src.name} onChange={name => patch({ name })} />
          {api ? <>
            <Operations label="接口路径" endpoints={endpoints} value={src.path}
              onChange={path => patch({ path, bindings: {}, fixed_query: {}, auth_profile: endpoints.find(e => e.path === path)?.auth_required ? roles[0] : null })} />
            <Choice label="只读角色" value={src.auth_profile} onChange={v => patch({ auth_profile: v || null })}>
              <option value="">未绑定</option>
              {roles.map(role => <option key={role} value={role}>{role}</option>)}
            </Choice>
          </> : <>
            <Choice label="页面类型" value={src.channel} onChange={channel => patch({ channel: channel as Source['channel'] })}>
              <option value="web">网页</option><option value="h5">H5</option><option value="admin">管理后台</option>
            </Choice>
            <TextField label="站内路径" value={src.path} onChange={path => patch({ path })} placeholder="/detail/{id}" />
          </>}
        </div>
        {api && op && <details><summary className="lg-muted cursor-pointer">查看契约字段和参数</summary>
          <p className="break-all">{op.params?.map(p => p.name + (p.required ? '（必需）' : '')).join('、')}</p>
          <ul className="max-h-48 overflow-y-auto break-all">{op.fields?.map(f =>
            <li key={f.path}><code>{f.path}</code> · {f.type} {f.description}</li>)}</ul>
        </details>}
        {op?.auth_required && !roles.length && <p role="alert">此接口需要认证，请在补充导入中设置只读令牌。</p>}
        <Mapping title="请求参数" values={src.bindings} keys={params} options={['$subject', ...refs]}
          onChange={v => patch({ bindings: v as Links })} />
        {api && (!!op?.params?.some(p => p.in === 'query') || !!Object.keys(src.fixed_query ?? {}).length) &&
          <Mapping title="固定查询参数" values={src.fixed_query} keys={op?.params?.filter(p => p.in === 'query').map(p => p.name)}
            onChange={v => patch({ fixed_query: v as Links })} />}
        {!api && <Mapping title="可见元素" values={src.selectors} options={['[data-testid="identifier"]']}
          onChange={v => patch({ selectors: v as Links })} />}
        {api && <div className={grid}>
          <TextField label="响应数据路径" value={src.rows} options={top} placeholder="空表示响应根节点"
            onChange={v => patch({ rows: v || null })} />
          <Toggle label="该来源返回集合" value={src.collection} onChange={collection => patch({ collection })} />
        </div>}
        {api && <p className="lg-muted text-xs">分组列表可填 data.groups[].items，需勾选集合。字段中的数组从 0 计数，如 values.0。固定查询参数仅用于公开的日期、分类等，不要填写凭据。</p>}
        {i > 0 && <>
          <Mapping title="关联键" values={src.joins} keys={fields} options={['$subject', ...refs]}
            onChange={v => patch({ joins: v as Links })} />
          <Mapping title="事件过滤" values={src.filters} keys={fields} typed onChange={filters => patch({ filters })} />
        </>}
        {src.collection && <div className={grid}>
          <TextField label="事件唯一标识" value={src.event_id} options={fields} onChange={v => patch({ event_id: v || null })} />
          <TextField label="数据截至时间" value={src.watermark} options={top} onChange={v => patch({ watermark: v || null })} />
          <TextField label="总条数字段" value={src.total} options={top} onChange={v => patch({ total: v || null })} />
          <TextField label="分页请求参数" value={src.cursor_param} options={params} onChange={v => patch({ cursor_param: v || null })} />
          <TextField label="下一页游标" value={src.next_cursor} options={top} onChange={v => patch({ next_cursor: v || null })} />
          <Toggle label="已确认契约返回完整集合" value={src.complete} onChange={complete => patch({ complete })} />
        </div>}
        {i > 0 && <div className="flex flex-wrap gap-2">
          {i > 1 && <GlassButton size="sm" aria-label={'上移来源 ' + src.name} onClick={() => move(i, -1)}>上移来源</GlassButton>}
          {i < sources.length - 1 && <GlassButton size="sm" aria-label={'下移来源 ' + src.name} onClick={() => move(i, 1)}>下移来源</GlassButton>}
          <GlassButton size="sm" onClick={() => onChange(sources.filter((_, k) => k !== i))}>移除来源</GlassButton>
        </div>}
      </details>
    })}
    <div className="flex flex-wrap gap-2">
      <GlassButton size="sm" onClick={() => add('api')}>关联其他接口</GlassButton>
      <GlassButton size="sm" onClick={() => add('web')}>关联页面证据</GlassButton>
    </div>
  </div>
}
