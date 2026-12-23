import { useState } from 'react'
import { Badge, Button, Input } from '@/ui'
import type { QaBusinessTargets, QaPackSummary, QaSuiteSummary } from '@/api/qaAgent'

const NEWS = 'cross-end-sync'
const CHAT = 'chat-recall-reconnect'
const AD = 'halftime-ad-recovery'
const FLOWS: Record<string, string> = {
  [NEWS]: '资讯跨端同步',
  [CHAT]: '聊天室撤回与重连',
  [AD]: '中场广告关闭与恢复',
}
const SPORTS: Record<string, string> = { football: '足球', basketball: '篮球' }
const CLIENTS = { pc: 'PC', h5: 'H5', android: 'Android', ios: 'iOS' }
const FIELDS: Record<string, Record<string, string>> = {
  [CHAT]: {
    event_id: '撤回事件 ID', room_id: '原房间 ID', message_id: '消息 ID',
    control_room_id: '对照房间 ID', control_message_id: '对照消息 ID',
  },
  [AD]: {
    event_id: '关闭事件 ID', match_id: '比赛 ID', slot_id: '广告位 ID',
    activity_id: '活动 ID', activity_version: '活动版本', stream_id: '直播流 ID',
  },
  konfi: { form_key: 'Konfi 表单键', config_version: '配置版本', channel: '渠道', locale: '语言' },
  db: { user_alias: '用户别名' },
  log: { trace_id: '跟踪 ID', service: '服务名' },
}

export function isBusinessSuite(pack: QaPackSummary, id: string) {
  return Boolean(pack.slug) && Object.keys(FLOWS).includes(id)
}

interface ChoicesProps {
  title: string
  options: Record<string, string>
  selected: string[]
  onChange: (values: string[]) => void
  requiredKey?: string
  descriptions?: Record<string, string>
}

function Choices({ title, options, selected, onChange, requiredKey, descriptions }: ChoicesProps) {
  return (
    <fieldset className="min-w-0 space-y-1.5">
      <legend className="font-medium">
        {title}
        {descriptions && <span className="ml-2 text-muted-foreground">已选 {selected.length} 站</span>}
      </legend>
      <div className={descriptions ? 'grid gap-2 sm:grid-cols-2 lg:grid-cols-3' : 'flex flex-wrap gap-2'}>
        {Object.entries(options).map(([value, label]) => {
          const checked = selected.includes(value)
          return (
            <label key={value} className={'flex min-w-0 cursor-pointer items-center gap-2 rounded-md border px-2.5 py-2 ' +
              (checked ? 'border-primary/60 bg-primary/5' : 'bg-background hover:border-primary/40')}>
              <input type="checkbox" className="shrink-0 accent-primary" checked={checked} disabled={requiredKey === value}
                onChange={() => onChange(checked ? selected.filter(x => x !== value) : [...selected, value])} />
              {descriptions ? (
                <span className="min-w-0 break-words leading-5">
                  <span className="font-medium">{label}</span>
                  <span className="block text-muted-foreground">{descriptions[value]}</span>
                </span>
              ) : label}
            </label>
          )
        })}
      </div>
    </fieldset>
  )
}

interface Props {
  pack: QaPackSummary
  active: string
  onSelect: (id: string) => void
  onRun: (suite: QaSuiteSummary, targets: QaBusinessTargets) => void
  busy: boolean
}

function TargetForm({ pack, suite, onRun, busy }: Omit<Props, 'onSelect' | 'active'> & { suite: QaSuiteSummary }) {
  const id = suite.suite_id
  const news = id === NEWS
  const chat = id === CHAT
  const ad = id === AD
  const options = pack.news_sites ?? []
  const nativeNodes = pack.native_news_nodes
  const [sites, setSites] = useState<string[]>(() => options.some(s => s.site === 'g3_tv') ? ['g3_tv'] : [])
  const [sport, setSport] = useState('')
  const [newsId, setNewsId] = useState('')
  const [clients, setClients] = useState(['pc', 'h5'])
  const [sources, setSources] = useState<string[]>(ad ? ['konfi'] : [])
  const siteLabels = Object.fromEntries(options.map(s => [
    s.site, [s.site === 'g3_tv' ? '主站' : s.label, 'node ' + s.node].join(' · '),
  ]))
  const siteDescriptions = Object.fromEntries(options.map(s => [
    s.site, [s.sports.map(v => SPORTS[v] ?? v).join(' / '), s.locale].join(' · '),
  ]))
  const webCount = clients.filter(c => c === 'pc' || c === 'h5').length
  const nativeCount = clients.length - webCount
  const selectors = [id, ...sources].flatMap(key => Object.entries(FIELDS[key] ?? {}))
  const fields = chat ? [
    ...(webCount ? selectors : []),
    ...(nativeCount ? selectors.map(([k, title]) => ['app_' + k, 'App ' + title]) : []),
  ] : selectors
  const reason = clients.length < (news ? 1 : 2)
    ? (news ? '请至少选择一个前端' : '该场景需要至少两端独立观察')
    : chat && (webCount === 1 || nativeCount === 1) ? 'Web 和 App 需各自在同一账号体系内选择两端。'
    : news && !sites.length ? '请选择目标站点' : ''
  const incompatible = news && sport && options.some(o => sites.includes(o.site) && !o.sports.includes(sport))
  return (
    <form className="space-y-3 border-t pt-3" aria-label={FLOWS[id]} onSubmit={e => {
      e.preventDefault()
      if (busy || reason) return
      const form = new FormData(e.currentTarget)
      const targets: QaBusinessTargets = { clients }
      if (news) {
        targets.sites = sites
        if (sport) targets.sports = [sport]
        if (newsId.trim()) targets.news_id = newsId.trim()
      }
      if (ad) targets.phase = 'halftime'
      if (sources.length) targets.sources = sources
      for (const [key] of fields) targets[key] = String(form.get(key) ?? '').trim()
      onRun(suite, targets)
    }}>
      {news ? (
        <>
          <p className="text-muted-foreground leading-relaxed">
            从后台「内容管理 → 资讯列表」读取已上线稿件。栏目球类相同且「上线网站」已勾选目标 node 时应展示，其余组合应隐藏。
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1.5 font-medium">
              <span>资讯 ID（news_id）</span>
              <Input value={newsId} onChange={e => setNewsId(e.target.value)} maxLength={240}
                placeholder="留空时从后台自动选取一篇可比稿件" />
            </label>
            <label className="space-y-1.5 font-medium">
              <span>前端球类栏目</span>
              <select className="h-11 w-full rounded-md border bg-background px-3 text-sm" value={sport}
                onChange={e => setSport(e.target.value)}>
                <option value="">逐站检查全部开放栏目</option>
                <option value="football">足球</option>
                <option value="basketball">篮球</option>
              </select>
            </label>
          </div>
          <Choices title="目标站点（后台勾选结果由系统读取）" options={siteLabels} descriptions={siteDescriptions}
            selected={sites} onChange={setSites} />
          {incompatible && <p role="status">部分站点没有所选栏目，将单独标记为证据不足。</p>}
        </>
      ) : (
        <p className="text-muted-foreground leading-relaxed">
          {ad ? '按中场关闭事件核对广告素材、直播首帧、播放时钟和回前台表现。' : '按全局撤回事件核对历史消息、重连和切流，并对比另一个房间。'}
          只读核对已有测试事件，不触发线上操作。
        </p>
      )}
      <Choices title="观察端" selected={clients} options={CLIENTS} onChange={setClients} />
      <div className="space-y-1 text-xs leading-relaxed text-muted-foreground">
        {chat && <p>PC 和 H5 使用 Web 聊天室。Android 和 iOS 原生 App 的用户、禁言、弹幕和撤回事件独立，手机浏览器计入 H5。</p>}
        {news && nativeNodes?.android && <p>Android 原生应用单独核验 {nativeNodes.android} 节点。网站按各自映射的 node 检查。</p>}
        <p>
          {!nativeNodes?.ios && 'iPhone 待接入 Windows 真机自动化。'}
          {news && nativeNodes?.ios && <>iPhone 原生应用单独核验 {nativeNodes.ios} 节点。</>}
          选择 iOS 时需独立设备证据，H5 结果仅计入 H5。
        </p>
      </div>
      <Choices title="辅助对账" selected={sources} options={{ konfi: ad ? 'Konfi（必需）' : 'Konfi', db: '数据库', log: '日志' }}
        onChange={setSources} requiredKey={ad ? 'konfi' : undefined} />
      {fields.length > 0 && (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {fields.map(([key, title]) => (
            <label key={key} className="space-y-1.5 font-medium">
              <span>{chat && !key.startsWith('app_') ? 'Web ' + title : title}</span>
              <Input name={key} required maxLength={128} placeholder={key} pattern="[A-Za-z0-9_.:\-]+" />
            </label>
          ))}
        </div>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status" className="text-muted-foreground">
          {reason || 'Test5 只读核验。缺少账号、真机或对账授权时，报告会列出未验证项。'}
        </p>
        <Button type="submit" size="sm" disabled={busy || Boolean(reason)}>{busy ? '正在提交…' : '开始核验'}</Button>
      </div>
    </form>
  )
}

export function BusinessVerification({ pack, active, onSelect, onRun, busy }: Props) {
  const suites = Object.keys(FLOWS).map(k => pack.suites.find(s => s.suite_id === k && isBusinessSuite(pack, k)))
    .filter((s): s is QaSuiteSummary => Boolean(s && s.environment === 'test' && s.risk_level === 'L0'))
  if (!suites.length) return null
  const suite = suites.find(s => s.suite_id === active)
  return (
    <section className="rounded-lg border bg-muted/10 p-3 space-y-3 text-xs" aria-label="多端核验">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold mr-1 max-sm:mr-auto">多端核验</span>
        <Badge className="sm:order-last sm:ml-auto" variant="outline">只读</Badge>
        <div className="flex flex-wrap gap-2 max-sm:w-full">
          {suites.map(s => (
            <Button type="button" size="sm" variant={active === s.suite_id ? 'secondary' : 'outline'}
              aria-expanded={active === s.suite_id} key={s.suite_id} onClick={() => onSelect(active === s.suite_id ? '' : s.suite_id)}>
              {FLOWS[s.suite_id]}
            </Button>
          ))}
        </div>
      </div>
      {suite && <TargetForm key={suite.suite_id} pack={pack} suite={suite} onRun={onRun} busy={busy} />}
    </section>
  )
}
