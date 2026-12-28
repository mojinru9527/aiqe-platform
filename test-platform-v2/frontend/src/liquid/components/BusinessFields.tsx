import { useId, useState, type ReactNode } from 'react'
import type { FieldMap, Operation, Scalar, Source } from '../apiBusiness'
import { GlassButton } from '../primitives'

export const input = 'glass-sub w-full min-w-0 rounded-xl px-3 py-2 text-xs focus-visible:outline-2 focus-visible:outline-offset-2'
export const grid = 'grid gap-2 sm:grid-cols-2 xl:grid-cols-3'
type Entry = { label: string; value?: string | null; onChange: (v: string) => void }
export function TextField({ label, value, onChange, placeholder, options, readOnly }: Entry & {
  placeholder?: string; options?: string[]; readOnly?: boolean
}) {
  const id = useId()
  return (
    <label className="block min-w-0 space-y-1">
      <span className="lg-muted">{label}</span>
      <input className={input} aria-label={label} value={value ?? ''} readOnly={readOnly}
        onChange={e => onChange(e.target.value)} placeholder={placeholder} list={options?.length ? id : undefined} />
      {options?.length ? <datalist id={id}>{[...new Set(options)].map(v => <option key={v} value={v} />)}</datalist> : null}
    </label>
  )
}

export function Choice({ label, value, onChange, children }: Entry & { children: ReactNode }) {
  return (
    <label className="block min-w-0 space-y-1">
      <span className="lg-muted">{label}</span>
      <select className={input} aria-label={label} value={value ?? ''} onChange={e => onChange(e.target.value)}>
        {children}
      </select>
    </label>
  )
}

export function Toggle({ label, value, onChange }: { label: string; value?: boolean; onChange: (x: boolean) => void }) {
  return <label className="flex items-center gap-2 py-1.5">
    <input type="checkbox" checked={Boolean(value)} onChange={e => onChange(e.target.checked)} />{label}
  </label>
}

export function ScalarField({ label, value, onChange }: { label: string; value?: Scalar | null; onChange: (v: Scalar) => void }) {
  const kind = typeof (value ?? '')
  return <div className="grid min-w-0 grid-cols-[6rem_minmax(0,1fr)] gap-1">
    <Choice label={label + '类型'} value={kind} onChange={k => onChange(k === 'boolean' ? true : k === 'number' ? 0 : '')}>
      <option value="string">文本</option><option value="number">数字</option><option value="boolean">布尔值</option>
    </Choice>
    {kind === 'boolean' ? <Choice label={label} value={String(value)} onChange={v => onChange(v === 'true')}>
      <option value="true">true</option><option value="false">false</option>
    </Choice> : kind === 'number' ?
      <label className="min-w-0 space-y-1"><span className="lg-muted">{label}</span>
        <input className={input} aria-label={label} type="number" step="any" value={String(value ?? '')}
          onChange={e => onChange(Number(e.target.value))} />
      </label> : <TextField label={label} value={String(value ?? '')} onChange={onChange} />}
  </div>
}

export function sourceFields(src: Source, endpoints: Operation[]) {
  if (src.channel && src.channel !== 'api') return Object.keys(src.selectors ?? {})
  const op = endpoints.find(e => e.path === src.path)
  const prefix = src.rows ? src.rows + (src.collection ? '[].' : '.') : src.collection ? '[].' : ''
  return (op?.fields ?? []).filter(f => f.path.startsWith(prefix)).map(f => f.path.slice(prefix.length)).filter(Boolean)
}

export function references(sources: Source[], ops: Operation[], lines?: string | null) {
  const refs = sources.flatMap(s => sourceFields(s, ops).map(f => s.name + '.' + f))
  if (lines) {
    const prefix = sources[0]?.name + '.' + lines + '[].'
    refs.push(...refs.filter(r => r.startsWith(prefix)).map(r => 'line.' + r.slice(prefix.length)))
  }
  return refs
}

export function Mapping({ title, values, keys, options, typed, onChange }: {
  title: string; values?: FieldMap; keys?: string[]; options?: string[]; typed?: boolean; onChange: (v: FieldMap) => void
}) {
  const [key, setKey] = useState('')
  const [value, setValue] = useState<Scalar>('')
  const val = (name: string, v: Scalar, fn: (x: Scalar) => void) => typed
    ? <ScalarField label={name} value={v} onChange={fn} />
    : <TextField label={name} value={String(v)} options={options} onChange={fn} placeholder={options?.[0]} />
  const present = Object.keys(values ?? {})
  return (
    <fieldset className="min-w-0 space-y-1">
      <legend className="font-semibold">{title}</legend>
      {Object.entries(values ?? {}).map(([k, v]) => (
        <div key={k} className="grid grid-cols-[minmax(0,1fr)_auto] items-end gap-2">
          {val(title + ' · ' + k, v, x => onChange({ ...values, [k]: x }))}
          <GlassButton size="sm" aria-label={'移除' + title + k} onClick={() =>
            onChange(Object.fromEntries(Object.entries(values ?? {}).filter(([name]) => name !== k)))}>移除</GlassButton>
        </div>
      ))}
      <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)_auto] sm:items-end">
        <TextField label={title + '字段'} value={key} options={keys} onChange={setKey} />
        {val(title + '值', value, setValue)}
        <GlassButton size="sm" disabled={!key.trim() || present.includes(key.trim()) || value === ''}
          onClick={() => { onChange({ ...values, [key.trim()]: value }); setKey(''); setValue('') }}>添加{title}</GlassButton>
      </div>
    </fieldset>
  )
}
