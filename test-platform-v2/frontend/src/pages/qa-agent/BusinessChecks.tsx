import { Badge } from '@/ui'
import type { QaRunAssertion, QaRunCase, QaRunRecord } from '@/api/qaAgent'

const labels: Record<string, string> = {
  initial: '首屏', switched: '切换后', returned: '切回后',
  football: '足球', basketball: '篮球', admin: '后台', viewer: '访客',
  moderator: '房管', operator: '运营', control: '异房对照', auditor: '对账',
  IOS: 'iOS', ANDROID: 'Android', CONTROL: '异房对照', KONFI: 'Konfi', g3_tv: '主站',
}
const label = (value: unknown) => typeof value === 'string' ? (labels[value] ?? value) : ''
const text = (value: unknown) => typeof value === 'string' || typeof value === 'number' ? String(value) : ''
const fields = (value: unknown) => typeof value === 'object' && value ? value as Record<string, unknown> : {}

function Result({ status }: { status: string }) {
  return <Badge variant={status === 'PASS' ? 'secondary' : status === 'FAIL' ? 'destructive' : 'outline'}>
    {status}
  </Badge>
}

function Evidence({ row }: { row: QaRunAssertion }) {
  const scope = row.scope ?? {}
  if (!row.ref) return null
  const details = [
    row.role && label(row.role),
    row.observed_ms && new Date(row.observed_ms).toLocaleString(),
    typeof scope.link_count === 'number' && `本页 ${scope.link_count} 条，目标命中 ${text(scope.target_links)} 条`,
    typeof scope.exact_query === 'boolean' && (scope.exact_query ? '已追加 news_id 精查' : '已核对公开首页'),
    typeof scope.total === 'number' && `接口共 ${scope.total} 条`,
    scope.device_ref && '设备 ' + text(scope.device_ref),
    scope.source_ref && '来源 ' + text(scope.source_ref),
    scope.version_ref && '版本 ' + text(scope.version_ref),
    '核验 ' + row.ref,
  ].filter(Boolean)
  return (
    <details className="text-[11px] text-muted-foreground">
      <summary className="cursor-pointer w-fit">证据 {row.ref.slice(0, 8)}</summary>
      <p className="break-all">{details.join(' · ')}</p>
    </details>
  )
}

function Observations({ rows }: { rows: QaRunAssertion[] }) {
  const groups = new Map<string, QaRunAssertion[]>()
  for (const row of rows) {
    const scope = row.scope
    const key = [scope?.account_scope, scope?.site, scope?.node, scope?.sport].map(text).join('/')
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key)?.push(row)
  }
  return (
    <div className="divide-y rounded-md border bg-background">
      {Array.from(groups.entries()).map(([key, group]) => {
        const scope = group[0].scope ?? {}
        return (
          <div key={key}>
            {(scope.account_scope === 'web' || scope.account_scope === 'app') && (
              <div className="bg-muted/50 px-3 py-2 font-medium">
                {scope.account_scope === 'app' ? '原生 App 聊天室' : 'Web 聊天室'}
              </div>
            )}
            {Boolean(scope.site) && (
              <div className="flex flex-wrap gap-x-3 gap-y-1 bg-muted/50 px-3 py-2">
                <strong>{[label(scope.site), label(scope.sport), scope.node ? 'node ' + text(scope.node) : ''].filter(Boolean).join(' · ')}</strong>
                {typeof scope.sport_match === 'boolean' && (
                  <span>{scope.sport_match ? '球类相符' : '球类不符'}</span>
                )}
                {typeof scope.node_selected === 'boolean' && (
                  <span>{scope.node_selected ? '上线网站已勾选' : '上线网站未勾选'}</span>
                )}
              </div>
            )}
            <ul className="divide-y divide-border/60">
              {group.map((row, i) => (
                <li key={row.ref ?? i} className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-1 px-3 py-2 sm:grid-cols-[8rem_minmax(0,1fr)_auto]">
                  <div className="font-medium leading-5">
                    {label(row.path)} {label(row.scope?.phase)}
                  </div>
                  <div className="min-w-0 break-words leading-5 max-sm:col-span-2 max-sm:row-start-2">
                    <span className="text-muted-foreground">{text(row.expected)}</span>
                    <span className="mx-1.5 text-muted-foreground" aria-hidden="true">·</span>
                    <span className={row.status === 'FAIL' ? 'font-medium text-destructive' : ''}>{text(row.actual)}</span>
                    <Evidence row={row} />
                  </div>
                  <div><Result status={row.status} /></div>
                </li>
              ))}
            </ul>
          </div>
        )
      })}
    </div>
  )
}

function Goal({ item }: { item: QaRunCase }) {
  const target = fields(item.detail?.target)
  const clients = Array.isArray(target.clients) ? target.clients.map(v => label(text(v).toUpperCase())).join(' / ') : ''
  const nodes = Array.isArray(target.nodes) ? target.nodes.map(text).join('、') || '未勾选任何站点' : ''
  const observations = (item.assertions ?? []).filter(a => a.kind === 'business_observation')
  return (
    <article className="space-y-2">
      <div className="flex items-start justify-between gap-2">
        <h4 className="font-semibold leading-5">{item.title}</h4>
        <Result status={item.outcome} />
      </div>
      {Boolean(target.news_id) && (
        <p className="leading-relaxed break-words">
          后台稿件 <code className="font-mono break-all">{text(target.news_id)}</code> · {label(target.sport)} · 上线网站 {nodes}
        </p>
      )}
      {Boolean(target.event_id) && (
        <p className="break-all">事件 {text(target.event_id)} · {target.room_id ? '房间 ' + text(target.room_id) : '比赛 ' + text(target.match_id)} · 对象 {text(target.object_key)}</p>
      )}
      {clients && (
        <p className="text-muted-foreground">
          要求核验 {clients}
          {typeof item.detail?.first_observation_ms === 'number' &&
            ` · 首条有效观察 ${item.detail.first_observation_ms} ms`}
        </p>
      )}
      {observations.length ? <Observations rows={observations} /> :
        <p className="break-words">{item.reasons?.join(' · ') || '尚未取得本轮证据'}</p>}
    </article>
  )
}

export function BusinessChecks({ run }: { run: QaRunRecord }) {
  const summary = run.summary ?? {}
  const isBusiness = Array.isArray(summary.goal_suites)
  const cleanup = Array.isArray(summary.auth_cleanup) ? summary.auth_cleanup.map(fields) : []
  const leases = Array.isArray(summary.account_leases_released) ? summary.account_leases_released.map(fields) : []
  const issues = Array.isArray(summary.issue_history) ? summary.issue_history.map(fields) : []
  if (!isBusiness && !cleanup.length && !issues.length && !leases.length) return null
  const replay = summary.evidence_mode === 'replay'
  return (
    <section aria-label="核验结果" className="space-y-3 text-xs min-w-0">
      {isBusiness && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-semibold text-sm">逐项核验 · {run.passed_cases}/{run.total_cases} 通过</h3>
            <Badge variant="outline">{replay ? '模拟回放 · 仅验证规则' : 'Test5 · 本轮核验'}</Badge>
          </div>
          {Boolean(summary.evidence_warning) && (
            <p role="alert" className="text-destructive">{text(summary.evidence_warning)}，已撤销受影响的核验结论。</p>
          )}
          {run.cases?.map(item => <Goal key={item.case_id} item={item} />)}
        </>
      )}
      {cleanup.map((entry, index) => (
        <p key={index} className={entry.logout_verified === false ? 'text-destructive' : 'text-muted-foreground'}>
          {text(entry.profile)} · {entry.ownership === 'external' ? '外部会话，未代为退出' :
            entry.logout_verified ? '临时会话已退出并验证失效' : '退出未验证，请核对账号状态'}
        </p>
      ))}
      {leases.some(entry => entry.status !== 'FREE') && (
        <p className="font-semibold text-destructive">账号未正常释放，请在账号池核对租约及隔离状态。</p>
      )}
      {issues.length > 0 && (
        <details className="rounded-md border p-3">
          <summary className="font-medium cursor-pointer">回归变化 · {issues.length} 组</summary>
          <ul className="space-y-1.5 pt-2">
            {issues.map((item, index) => (
              <li key={index} className="break-words">
                {text(item.label)} · {text(item.state_label)} · 累计 {text(item.occurrences)} 次
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  )
}
