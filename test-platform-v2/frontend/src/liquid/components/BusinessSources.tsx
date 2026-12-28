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

export function BusinessSources({ data, draft, onChange }: {
  data: BusinessData; draft: Definition; onChange: (sources: Source[]) => void
}) {
  const { sources } = draft
  const { endpoints, roles } = data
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
      const top = op?.fields?.filter(f => !f.path.includes('[]')).map(f => f.path)
      const params = api ? op?.params?.map(p => p.name) :
        Array.from(src.path.matchAll(/\{([^}]+)\}/g), match => match[1])
      const patch = (p: Partial<Source>) => onChange(sources.map((s, k) => k === i ? { ...s, ...p } : s))
      return <details key={i} className="glass-sub space-y-3 rounded-xl p-3" open={!src.path || undefined}>
        <summary className="cursor-pointer break-all font-semibold">
          {i === 0 ? '详情' : '关联 ' + i} · {src.name} · {api ? 'GET' : src.channel} {src.path}
          {Object.entries(src.joins ?? {}).map(([field, val]) => <span className="lg-muted ml-2" key={field}>{field} = {val}</span>)}
        </summary>
        <div className={grid}>
          <TextField label="来源标识" readOnly={Boolean(src.path)} value={src.name} onChange={name => patch({ name })} />
          {api ? <>
            <Operations label="接口路径" endpoints={endpoints} value={src.path}
              onChange={path => patch({ path, bindings: {}, auth_profile: endpoints.find(e => e.path === path)?.auth_required ? roles[0] : null })} />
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
        {!api && <Mapping title="可见元素" values={src.selectors} options={['[data-testid="identifier"]']}
          onChange={v => patch({ selectors: v as Links })} />}
        {api && <div className={grid}>
          <TextField label="响应数据路径" value={src.rows} options={top} placeholder="空表示响应根节点"
            onChange={v => patch({ rows: v || null })} />
          <Toggle label="该来源返回集合" value={src.collection} onChange={collection => patch({ collection })} />
        </div>}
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
        {i > 0 && <GlassButton size="sm" onClick={() => onChange(sources.filter((_, k) => k !== i))}>移除来源</GlassButton>}
      </details>
    })}
    <div className="flex flex-wrap gap-2">
      <GlassButton size="sm" onClick={() => add('api')}>关联其他接口</GlassButton>
      <GlassButton size="sm" onClick={() => add('web')}>关联页面证据</GlassButton>
    </div>
  </div>
}
