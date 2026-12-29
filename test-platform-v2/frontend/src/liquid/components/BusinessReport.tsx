import { useMutation } from '@tanstack/react-query'
import { Link } from 'react-router'
import client from '@/api/client'
import { previewBusiness, recompute, type Binding, type Evaluated, type PreviewInput, type Scope, type VerdictRow } from '../apiBusiness'
import type { UnifiedRunSnapshot } from '../apiRuns'
import { GlassBadge, GlassButton } from '../primitives'
import { Correction, display, Relations } from './BusinessReview'

function Plan({ binding }: { binding: Binding }) {
  const sandbox = binding.rule_key?.startsWith('journey_sandbox:')
  const replay = binding.rule_key?.startsWith('journey_trace:')
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-2">
      <strong>{binding.title}</strong><GlassBadge tone="accent">{binding.subject}</GlassBadge>
      <span>{sandbox ? '交易沙箱 · 本机测试账本' : replay ? '离线复盘 · 不请求服务' : binding.origin === 'journey' ? (binding.write ? '受控写入 · 必须核验回滚' : '鉴权读取 · 不改业务数据') : binding.origin === 'sampled' ? '实测学习 · 仅检查本次一致性' : binding.revision ? '修订 ' + binding.revision.slice(0, 8) : '本次明确预期'}</span>
    </div>
    {binding.reads !== undefined && (sandbox ? <p>已通过 {binding.reads} 轮隔离事务检查</p> : replay ? <p>已印证 {binding.reads} 个独立对象</p>
      : <p>已完成 {binding.reads} 轮稳定性检查 · 本次仅核对指定状态和退出结果</p>)}
    {binding.origin === 'journey' && binding.reads === undefined && <p>已核验 {binding.support} 个独立对象 · 本轮{binding.write ? '复用字段 ' + (binding.active?.join('、') || '待交叉验证') : '只读核对'}</p>}
    {!!binding.steps?.length && <section aria-label="知识图谱测试计划" className="space-y-1">
      <strong>知识图谱计划 · {binding.steps.length} 步</strong>
      {binding.selection && <p>{binding.selection}</p>}
      {[...new Set(binding.steps.map(s => s.flow))].map(flow => <div key={flow} className="glass-sub rounded-xl p-3">
        <p className="font-medium">{flow}</p>
        <ol className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
          {binding.steps?.filter(s => s.flow === flow).map(s => <li key={s.id}><span className="lg-muted">{s.id}. </span>{s.action}</li>)}
        </ol>
      </div>)}
      <p className="lg-muted">按顺序执行，前序未通过或恢复未确认时停止。</p>
    </section>}
    {binding.lines && <p>按 {binding.lines} 逐行核对 · 行号 {binding.line_key}</p>}
    {!!binding.matched_aliases?.length && <p>命中叫法 · {binding.matched_aliases.join('、')}</p>}
    {binding.missing?.map(m => <p key={m} className="font-medium">缺证 · {m}</p>)}
    <details className="space-y-2">
      <summary className="cursor-pointer">查看 {binding.sources.length} 个来源{binding.origin !== 'journey' && '和 ' + binding.checks.length + ' 条断言'}</summary>
      <Relations rule={binding} />
      <div className="lg-muted break-all">关系编号 {binding.edge_ids.join('、') || '无'} · 计划摘要 {binding.digest}</div>
    </details>
  </div>
}

export function BusinessPreview({ body }: { body: Scope & PreviewInput }) {
  const preview = useMutation({ mutationFn: previewBusiness })
  const current = JSON.stringify(preview.variables) === JSON.stringify(body)
  const data = current ? preview.data : null
  if (body.environment !== 'test' || !body.pack_slug) return null
  return <div className="space-y-2 break-words text-xs">
    <div className="flex flex-wrap items-center justify-center gap-3">
      <GlassButton size="sm" disabled={!body.instruction.trim() || preview.isPending} onClick={() => preview.mutate(body)}>
        预览业务检查
      </GlassButton>
      <Link className="lg-muted underline" to="/v3/knowledge">管理项目业务规则</Link>
    </div>
    {current && preview.error && <p role="alert">{preview.error.message}</p>}
    {data && <div className="glass-sub space-y-2 rounded-xl p-3" aria-live="polite">
      <p className="lg-muted">仅预览计划，尚未访问测试目标</p>
      {data.business_binding && <Plan binding={data.business_binding} />}
      <p>{data.prompt || data.detail || data.error}</p>
      {data.choices?.map(c => <p key={c.key}>{c.title} · {c.words.join('、')} {c.rationale}</p>)}
    </div>}
  </div>
}

const names = { PASS: '通过', FAIL: '失败', BLOCKED: '缺证' }
function checkTitle(row: VerdictRow) {
  // Rule identifiers cannot contain a hyphen. Preserve the entire line key after it.
  const separator = row.id.indexOf('-')
  if (!row.kind || separator < 0) return row.label
  return '明细 ' + row.id.slice(separator + 1) + ' · ' + row.label
}

function timeLimit(row: VerdictRow) {
  const limit = row.expected
  if (row.kind !== 'elapsed_lte' || !limit || typeof limit !== 'object' ||
      !('seconds_lte' in limit) || typeof limit.seconds_lte !== 'number') return null
  return { seconds: limit.seconds_lte, from: 'from' in limit ? display(limit.from) : null }
}

function comparison(row: VerdictRow) {
  if (row.expected == null && row.actual == null) return row.reason
  const limit = timeLimit(row)
  if (limit) {
    const times = row.actual
    if (Array.isArray(times) && !times.length) return '预期 0 至 ' + limit.seconds + ' 秒　无对应事件'
    const actual = Array.isArray(times) ? times.map(seconds => display(seconds) + ' 秒').join('、') : display(times)
    return '预期 0 至 ' + limit.seconds + ' 秒　实测 ' + actual
  }
  const actual = Array.isArray(row.actual) ? row.actual.map(display).join('、') || '无对应记录' : display(row.actual)
  return '预期 ' + display(row.expected) + '　实测 ' + actual
}

function expectation(row: VerdictRow) {
  if (row.expected_from === 'instruction') return '本次提问'
  if (row.expected_from?.startsWith('line.')) return '当前明细的 ' + row.expected_from.slice(5)
  if (row.expected_from?.startsWith('main.')) return '主记录的 ' + row.expected_from.slice(5)
  return row.expected_from || '冻结规则'
}

function explained(result: Evaluated) {
  return result.checks.map(row => {
    const reason = result.diagnostics?.[row.id]
    return row.status === 'BLOCKED' && typeof reason === 'string' ? { ...row, reason } : row
  })
}

function Checks({ rows }: { rows: VerdictRow[] }) {
  return <div className="space-y-2">{rows.map((row, index) => (
    <details key={row.id + index} className="glass-sub space-y-2 rounded-xl p-2.5" open={row.status === 'FAIL' || undefined}>
      <summary className="cursor-pointer break-words">
        <GlassBadge tone={row.status === 'PASS' ? 'success' : row.status === 'FAIL' ? 'danger' : 'warning'}>{names[row.status]}</GlassBadge>
        {' '}<strong className="break-all">{checkTitle(row)}</strong>
        <span className="mt-1 block whitespace-pre-wrap break-all">{comparison(row)}</span>
      </summary>
      <div className="lg-muted space-y-1 [overflow-wrap:anywhere]">
        {row.reason && (row.expected != null || row.actual != null) && <p>{row.reason}</p>}
        {row.source && <p>{row.source}{row.field && '.' + row.field} · 预期来自 {expectation(row)}</p>}
        {timeLimit(row)?.from && <p>起算时间 {timeLimit(row)?.from}</p>}
        {row.matched != null && <p>命中 {row.matched} 条 · 排除 {row.excluded} 条 · 重复投递 {row.duplicate_deliveries ?? 0} 次</p>}
        {!!row.exclusion_examples?.length && <details>
          <summary className="cursor-pointer">查看排除示例（{row.exclusion_examples.length} 条）</summary>
          <ol className="list-decimal space-y-1 pl-5">
            {row.exclusion_examples.map((record, i) => <li key={i}>
              {Object.entries(record).map(([key, value]) => key + ' = ' + display(value)).join('、')}
            </li>)}
          </ol>
        </details>}
        {!!row.event_ids?.length && <p>事件 {row.event_ids.join('、')}</p>}
        {row.watermark && <p>数据截至 {row.watermark}</p>}
        <p>检查编号 {row.id}</p>
        {row.evidence && <p>证据 {row.evidence} {row.reference_evidence}</p>}
      </div>
    </details>
  ))}</div>
}

function Recheck({ result, id }: { result: Evaluated; id: string }) {
  const replay = useMutation({ mutationFn: (current: boolean) => recompute(id, current) })
  const download = useMutation({
    mutationFn: async () => {
      const path = '/qa-agent/v2/runs/' + encodeURIComponent(id) + '/artifacts/' + encodeURIComponent(result.artifact_id!)
      const blob = await client.get<Blob, Blob>(path, { responseType: 'blob' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = id + '-observations.json'
      a.click()
      setTimeout(() => URL.revokeObjectURL(url), 5000)
    },
  })
  const data = replay.data
  return <div className="space-y-2">
    <p className="lg-muted break-all">证据摘要 {result.evidence_digest}</p>
    <div className="flex flex-wrap gap-2">
      <GlassButton size="sm" disabled={download.isPending} onClick={() => download.mutate()}>下载脱敏证据</GlassButton>
      <GlassButton size="sm" disabled={replay.isPending} onClick={() => replay.mutate(false)}>按原规则重算</GlassButton>
      {(result.revision || result.rule_key?.startsWith('observed_')) && <GlassButton size="sm" disabled={replay.isPending} onClick={() => replay.mutate(true)}>按当前规则重算</GlassButton>}
    </div>
    {(replay.error || download.error) && <p role="alert">{replay.error?.message || download.error?.message}</p>}
    {data && <div className="space-y-2" aria-live="polite">
      <p className="font-semibold">{data.use_current ? '当前规则' : '冻结规则'}重算 · {names[data.original_outcome as VerdictRow['status']]} → {names[data.result.outcome]}</p>
      <p>{data.changed.length ? '变化断言 · ' + data.changed.join('、') : '断言结果一致'}。未重新请求目标，原报告不变。</p>
      <Checks rows={explained(data.result).filter(r => data.changed.includes(r.id))} />
    </div>}
  </div>
}

export function BusinessReport({ snapshot }: { snapshot: UnifiedRunSnapshot }) {
  const { session, report, run_id, pack_slug, environment, version_id } = snapshot
  const provenance = session.planning_provenance as { business_binding?: Binding } | undefined
  const binding = provenance?.business_binding
  const rows = report?.sub_goal_results?.filter(r => r.mode === 'business_check') ?? []
  const learning = report?.learning ?? []
  if (!binding?.title && !rows.length && !learning.length) return null
  return <section aria-label="业务证据" className="space-y-3 break-words text-xs">
    {binding?.title && <Plan binding={binding} />}
    {rows.map((row, i) => {
      const result = (row.evidence as { business_result?: Evaluated })?.business_result
      return <div className="space-y-2" key={i}>
        {!result && <p className="whitespace-pre-wrap">{String(row.reason || '缺少业务证据')}</p>}
        {result?.journey && <p className="lg-muted">共 {result.requests} 次服务请求
          {!result.journeys?.length && result.journey.subject && ' · 对象摘要 ' + result.journey.subject.slice(0, 12)}
          {' · 证据摘要 ' + result.evidence_digest.slice(0, 12)}
        </p>}
        {result?.journeys?.map(j => <p key={j.label}>
          {j.label} · {j.status}
          {!!j.book?.length && ' · 隔离账本 ' + j.book.join(' → ')}
          {j.business_code && ' · 业务状态 ' + j.business_code}
          {j.subject && ' · 对象摘要 ' + j.subject.slice(0, 12)}
          {!!j.path.length && ' · ' + j.path.map(v => v === 'present' ? '已加入' : '未加入').join(' → ')}
        </p>)}
        {result && <Checks rows={explained(result)} />}
        {result?.artifact_id && rows.length === 1 && <Recheck id={run_id} result={result} />}
      </div>
    })}
    {!!learning.length && <div className="space-y-1">
      <Link to="/v3/knowledge" className="font-semibold underline">查看项目知识库</Link>
      {learning.map((item, i) => <p key={i}>{item.title}</p>)}
    </div>}
    {binding?.revision && report && <Correction scope={{ pack_slug, environment, version_id }} revision={binding.revision} run={run_id} />}
  </section>
}
