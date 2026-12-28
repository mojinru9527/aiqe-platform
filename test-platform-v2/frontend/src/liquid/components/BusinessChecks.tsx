import { checkKinds, type BusinessCheck, type Definition, type Operation } from '../apiBusiness'
import { GlassButton } from '../primitives'
import { Choice, grid, references, ScalarField, sourceFields, TextField } from './BusinessFields'

export function BusinessChecks({ draft, endpoints, onChange }: {
  draft: Definition; endpoints: Operation[]; onChange: (checks: BusinessCheck[]) => void
}) {
  const { checks, sources, lines } = draft
  const add = () => {
    let n = checks.length + 1
    while (checks.some(c => c.id === 'check_' + n)) n++
    onChange([...checks, { id: 'check_' + n, label: '', source: sources[0].name, kind: 'eq', field: '', expected: '' }])
  }
  return <div className="space-y-3">
    {checks.map((c, i) => {
      const patch = (p: Partial<BusinessCheck>) => onChange(checks.map((x, j) => i === j ? { ...x, ...p } : x))
      const chosen = sources.find(s => s.name === c.source)
      const values = chosen ? sourceFields(chosen, endpoints) : []
      const timed = c.kind === 'elapsed_lte'
      const field = c.kind !== 'count' && c.kind !== 'event_count'
      const refs = references(sources, endpoints, lines).filter(f => !f.startsWith(c.source + '.'))
      const changeKind = (v: string) => {
        const kind = v as BusinessCheck['kind']
        const count = kind === 'count' || kind === 'event_count'
        const literal = !['unique', 'elapsed_lte'].includes(kind)
        patch({ kind, field: count ? null : c.field, seconds: kind === 'elapsed_lte' ? c.seconds : null,
          expected: literal ? (count ? 1 : kind === 'sum' ? 0 : '') : null, reference: kind === 'elapsed_lte' ? '' : null })
      }
      return <fieldset key={c.id} className="glass-sub space-y-2 rounded-xl p-3">
        <legend className="font-semibold">{i + 1} · {c.label || '新增断言'}</legend>
        <div className={grid}>
          <TextField label="断言名称" value={c.label} onChange={label => patch({ label })} />
          <Choice label="计算方式" value={c.kind} onChange={changeKind}>
            {Object.entries(checkKinds).map(([kind, title]) => <option key={kind} value={kind}>{title}</option>)}
          </Choice>
          <Choice label="取值来源" value={c.source} onChange={source => patch({ source, field: null })}>
            {sources.map(s => <option key={s.name} value={s.name}>{s.name} · {s.path}</option>)}
            {lines && <option value="line">当前明细</option>}
          </Choice>
          {field && <TextField label={timed ? '完成时间字段' : '核对字段'} value={c.field} options={values} onChange={field => patch({ field })} />}
          {!timed && c.kind !== 'unique' && <Choice label="预期依据" value={c.reference != null ? 'field' : 'value'}
            onChange={v => patch({ expected: v === 'value' ? (field && c.kind !== 'sum' ? '' : 1) : null, reference: v === 'field' ? '' : null })}>
            <option value="field">关联来源字段</option><option value="value">固定预期</option>
          </Choice>}
          {timed && <TextField label="时限（秒）" value={c.seconds != null ? String(c.seconds) : ''}
            onChange={v => { if (/^\d*$/.test(v)) patch({ seconds: v ? Number(v) : null }) }} />}
          {c.kind !== 'unique' && (timed || c.reference != null ?
            <TextField label={timed ? '起算时间字段' : '预期来源字段'} value={c.reference} options={['$subject', ...refs]}
              onChange={reference => patch({ reference })} />
            : <ScalarField label="预期值" value={c.expected} onChange={expected => patch({ expected })} />)}
        </div>
        {c.kind === 'event_count' && !chosen?.event_id && <p className="lg-muted">来源缺少事件标识，执行时无法证明事件次数。</p>}
        <div className="flex items-center justify-between">
          <code className="lg-muted">{c.id}</code>
          <GlassButton size="sm" onClick={() => onChange(checks.filter((_, j) => j !== i))}>移除断言</GlassButton>
        </div>
      </fieldset>
    })}
    <GlassButton size="sm" onClick={add}>添加断言</GlassButton>
  </div>
}
