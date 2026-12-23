import { lazy, Suspense, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'
import { toast } from 'sonner'
import PageHeader from '@/components/PageHeader'
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Input,
  Label,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from '@/ui'
import { Bell, Clock, KeyRound, Link2, Loader2, Pause, Play, Plus, ShieldCheck } from '@/lib/icons'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import {
  createQaSchedule,
  fetchQaAccounts,
  fetchQaPackDetail,
  fetchQaPacks,
  fetchQaSchedules,
  registerQaAccount,
  syncQaLanhu,
  testQaNotify,
  toggleQaSchedule,
  triggerQaSchedule,
  unlockQaAccount,
  updateQaIntegrations,
  upsertQaPack,
  type QaAccountLease,
  type QaPackDetail,
  type QaPackSummary,
  type QaSchedule,
} from '@/api/qaAgent'

const AiConfigPage = lazy(() => import('@/pages/ai-config'))
const EnvironmentPage = lazy(() => import('@/pages/environment'))
const SchedulePage = lazy(() => import('@/pages/schedule'))

function scheduledSuites(pack: QaPackSummary) {
  return pack.suites.filter(s => !s.tags.some(tag => tag === 'local-mock-only' || tag === 'requires-event'))
}

export default function ProjectSetupPage() {
  useDocumentTitle('项目配置包 · AI 测试 Agent')
  const [searchParams] = useSearchParams()
  const [tab, setTab] = useState(searchParams.get('tab') || 'pack')
  const [packs, setPacks] = useState<QaPackSummary[]>([])
  const [selectedSlug, setSelectedSlug] = useState('demo-webapp')
  const [detail, setDetail] = useState<QaPackDetail | null>(null)
  const [newSlug, setNewSlug] = useState('')
  const [newName, setNewName] = useState('')
  const [newWebUrl, setNewWebUrl] = useState('')
  const [newApiUrl, setNewApiUrl] = useState('')
  const [newAdminUrl, setNewAdminUrl] = useState('')
  const [creating, setCreating] = useState(false)

  // Account Pool state
  const [accounts, setAccounts] = useState<QaAccountLease[]>([])
  const [accRole, setAccRole] = useState('user')
  const [accLabel, setAccLabel] = useState('')
  const [accSecretRef, setAccSecretRef] = useState('')
  const [savingAcc, setSavingAcc] = useState(false)

  // Declarative Schedules state
  const [schedules, setSchedules] = useState<QaSchedule[]>([])
  const [schedSuiteId, setSchedSuiteId] = useState('')
  const [schedInterval, setSchedInterval] = useState(60)
  const [schedMaxRuns, setSchedMaxRuns] = useState(0)
  const [schedConfirm, setSchedConfirm] = useState(false)
  const availableSuites = detail?.slug === selectedSlug ? scheduledSuites(detail) : []
  const scheduled = availableSuites.find(s => s.suite_id === schedSuiteId)
  const needsConfirmation = Boolean(scheduled && scheduled.risk_level !== 'L0')
  const canSchedule = Boolean(scheduled && (!needsConfirmation || (schedConfirm && scheduled.template_hash)))
  const [creatingSched, setCreatingSched] = useState(false)
  const [busySchedId, setBusySchedId] = useState<string | null>(null)

  // Lanhu & Notification integrations state
  const [lanhuProject, setLanhuProject] = useState('')
  const [lanhuJobs, setLanhuJobs] = useState<Array<{ id: number; name: string; status: string }>>([])
  const [notifEnabled, setNotifEnabled] = useState(false)
  const [notifChannel, setNotifChannel] = useState('dingtalk_app')
  const [notifWebhook, setNotifWebhook] = useState('')
  const [notifRobotCode, setNotifRobotCode] = useState('')
  const [notifUserIds, setNotifUserIds] = useState('')
  const [notifConvId, setNotifConvId] = useState('')
  const [notifFailOnly, setNotifFailOnly] = useState(true)
  const [savingInt, setSavingInt] = useState(false)
  const [testingNotify, setTestingNotify] = useState(false)

  const loadAll = async (targetSlug?: string) => {
    try {
      const list = await fetchQaPacks()
      setPacks(list)
      const slug = targetSlug || (list.some((p) => p.slug === selectedSlug) ? selectedSlug : list[0]?.slug || '')
      if (slug) {
        setSelectedSlug(slug)
        const [packDetail, accList, schedList, lanhuRes] = await Promise.all([
          fetchQaPackDetail(slug),
          fetchQaAccounts(slug).catch(() => []),
          fetchQaSchedules(slug).catch(() => []),
          syncQaLanhu(slug).catch(() => ({ pack_slug: slug, lanhu_project: '', synced_job_count: 0, jobs: [] })),
        ])
        setDetail(packDetail)
        setAccounts(accList)
        setSchedules(schedList)
        setLanhuProject(packDetail.sources.lanhu_project || '')
        setLanhuJobs(lanhuRes.jobs || [])
        setNotifEnabled(Boolean(packDetail.notifications?.enabled))
        setNotifChannel(packDetail.notifications?.channel || 'dingtalk_app')
        setNotifWebhook(packDetail.notifications?.webhook_url || '')
        setNotifRobotCode(packDetail.notifications?.robot_code || '')
        setNotifUserIds(packDetail.notifications?.user_ids || '')
        setNotifConvId(packDetail.notifications?.open_conversation_id || '')
        setNotifFailOnly(packDetail.notifications?.notify_on_fail_only ?? true)
        const choices = scheduledSuites(packDetail)
        setSchedConfirm(false)
        setSchedSuiteId(current => choices.some(s => s.suite_id === current) ? current : choices[0]?.suite_id ?? '')
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '加载项目配置包失败')
    }
  }

  useEffect(() => {
    void loadAll()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleCreatePack = async () => {
    if (!newSlug.trim() || !newName.trim()) {
      toast.error('请填写项目标识（英文小写）与项目名称')
      return
    }
    setCreating(true)
    try {
      const origins = [newWebUrl, newApiUrl, newAdminUrl]
        .map((u) => {
          try { return new URL(u.trim()).origin } catch { return '' }
        })
        .filter(Boolean)
      await upsertQaPack({
        slug: newSlug.trim().toLowerCase(),
        display_name: newName.trim(),
        description: '通过项目配置包零代码接入的新项目',
        platforms: ['api', 'web', 'admin'],
        environments: {
          test: {
            name: 'test',
            is_production: false,
            web_url: newWebUrl.trim(),
            api_url: newApiUrl.trim(),
            admin_url: newAdminUrl.trim(),
          },
        },
        target_boundary: { allowed_origins: origins },
        risk_policy: {
          l0_auto_run: true,
          l1_require_template_approval: true,
          l1_require_teardown: true,
          l2_require_human_confirm: true,
          forbid_prod_writes: true,
        },
      })
      toast.success(`已创建新项目配置包：${newName}（零后端代码改动即可复用全部 AI Agent 能力）`)
      const createdSlug = newSlug.trim().toLowerCase()
      setNewSlug('')
      setNewName('')
      setNewWebUrl('')
      setNewApiUrl('')
      setNewAdminUrl('')
      await loadAll(createdSlug)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '创建项目配置包失败')
    } finally {
      setCreating(false)
    }
  }

  const handleRegisterAccount = async () => {
    if (!accLabel.trim()) {
      toast.error('请填写账号槽位标签（例如 test5-user-slot-1）')
      return
    }
    setSavingAcc(true)
    try {
      await registerQaAccount({
        pack_slug: selectedSlug,
        role: accRole.trim() || 'user',
        account_label: accLabel.trim(),
        secret_ref: accSecretRef.trim() || '${SECRET:TEST_USER_TOKEN}',
      })
      setAccLabel('')
      setAccSecretRef('')
      setAccounts(await fetchQaAccounts(selectedSlug))
      toast.success('已登记测试账号池槽位（支持并发租约锁、Fencing Token 与异常退出自动隔离）')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '登记账号槽位失败')
    } finally {
      setSavingAcc(false)
    }
  }

  const handleUnlockAccount = async (lease: QaAccountLease) => {
    try {
      await unlockQaAccount(lease.id, `人工已核对 ${lease.account_label} 会话清理完成并解除隔离`)
      setAccounts(await fetchQaAccounts(selectedSlug))
      toast.success(`账号槽位 ${lease.account_label} 已解除隔离`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '解除隔离失败')
    }
  }

  const handleCreateSchedule = async () => {
    if (!scheduled || !canSchedule) {
      toast.error('请核对巡检套件并完成所需的确认')
      return
    }
    setCreatingSched(true)
    try {
      await createQaSchedule({
        pack_slug: selectedSlug,
        suite_id: scheduled.suite_id,
        environment: scheduled.environment,
        interval_minutes: schedInterval,
        max_runs: schedMaxRuns,
        human_confirmed: needsConfirmation && schedConfirm,
        template_hash: scheduled.template_hash,
      })
      setSchedConfirm(false)
      setSchedules(await fetchQaSchedules(selectedSlug))
      toast.success('已创建声明式定时巡检任务')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '创建定时任务失败')
    } finally {
      setCreatingSched(false)
    }
  }

  const handleToggleSchedule = async (item: QaSchedule) => {
    setBusySchedId(item.id)
    try {
      await toggleQaSchedule(item.id, !item.enabled)
      setSchedules(await fetchQaSchedules(selectedSlug))
      toast.success(item.enabled ? '定时任务已暂停' : '定时任务已恢复启用')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '切换状态失败')
    } finally {
      setBusySchedId(null)
    }
  }

  const handleTriggerSchedule = async (item: QaSchedule) => {
    setBusySchedId(item.id)
    try {
      const res = await triggerQaSchedule(item.id)
      setSchedules(await fetchQaSchedules(selectedSlug))
      toast.success(`已触发定时巡检：${res.run.outcome}（通过 ${res.run.passed_cases}/${res.run.total_cases}）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '触发失败')
    } finally {
      setBusySchedId(null)
    }
  }

  const handleSaveIntegrations = async () => {
    setSavingInt(true)
    try {
      const updated = await updateQaIntegrations(selectedSlug, {
        lanhu_project: lanhuProject,
        notifications: {
          enabled: notifEnabled,
          channel: notifChannel,
          webhook_url: notifWebhook,
          robot_code: notifRobotCode,
          user_ids: notifUserIds,
          open_conversation_id: notifConvId,
          notify_on_fail_only: notifFailOnly,
        },
      })
      setDetail(updated)
      toast.success('已保存蓝湖连接器与通知 Webhook 配置')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存集成配置失败')
    } finally {
      setSavingInt(false)
    }
  }

  const handleTestNotify = async () => {
    setTestingNotify(true)
    try {
      const res = await testQaNotify(selectedSlug)
      if (res.sent) {
        toast.success(`通知测试发送成功（${res.channel} · ${res.detail}）`)
      } else {
        toast.warning(`通知未发送：${res.reason || res.detail || '请先填写合法 Webhook URL 并保存'}`)
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '测试通知失败')
    } finally {
      setTestingNotify(false)
    }
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="项目配置包（多项目复用中心）"
        description="将项目域名白名单、L0/L1/L2 自治策略、账号池租约、Gemini 多模态模型与定时巡检收拢在一页；接入新项目无需改动任何后端代码。"
      />

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="pack">项目包与安全边界</TabsTrigger>
          <TabsTrigger value="ai">AI 模型（DeepSeek / Gemini）</TabsTrigger>
          <TabsTrigger value="env">目标环境与账号池</TabsTrigger>
          <TabsTrigger value="integrations">蓝湖连接器与通知</TabsTrigger>
          <TabsTrigger value="schedule">定时巡检</TabsTrigger>
        </TabsList>

        <TabsContent value="pack" className="mt-4 space-y-4">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            <Card className="lg:col-span-5">
              <CardHeader>
                <CardTitle className="text-base">已有项目配置包（{packs.length}）</CardTitle>
                <CardDescription className="text-xs">点击切换查看配置、账号池与定时巡检。</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                {packs.map((p) => (
                  <button
                    key={p.slug}
                    type="button"
                    onClick={() => void loadAll(p.slug)}
                    className={`w-full rounded-lg border p-3 text-left transition-colors ${
                      selectedSlug === p.slug ? 'border-primary bg-muted/60' : 'hover:bg-muted/30'
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="text-sm font-semibold">{p.display_name}</span>
                      <Badge variant="secondary">{p.suite_count} 套件</Badge>
                    </div>
                    <p className="mt-1 text-xs text-muted-foreground">{p.slug} · {p.platforms.join(' / ')}</p>
                  </button>
                ))}
              </CardContent>
            </Card>

            <Card className="lg:col-span-7">
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <ShieldCheck className="size-4 text-primary" />
                  {detail ? `${detail.display_name} · 安全与自治边界` : '选择配置包'}
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-3 text-xs">
                {detail && (
                  <>
                    <div className="flex flex-wrap gap-2">
                      <Badge variant="secondary">L0 自动放行：{detail.risk_policy.l0_auto_run ? '开启' : '关闭'}</Badge>
                      <Badge variant="outline">L1 强制回滚：{detail.risk_policy.l1_require_teardown ? '开启' : '关闭'}</Badge>
                      <Badge variant="outline">生产禁写：{detail.risk_policy.forbid_prod_writes ? '硬禁止' : '关闭'}</Badge>
                    </div>
                    <div>
                      <p className="font-semibold mb-1">允许访问的测试域名白名单（{detail.target_boundary.allowed_origins.length}）：</p>
                      <div className="flex flex-wrap gap-1.5">
                        {detail.target_boundary.allowed_origins.map((o) => <Badge key={o} variant="outline">{o}</Badge>)}
                      </div>
                    </div>
                    <div>
                      <p className="font-semibold mb-1">业务规则 / Oracle（已注入给 AI Agent）：</p>
                      <ul className="list-disc pl-4 space-y-1 text-muted-foreground">
                        {detail.sources.business_rules.map((r) => (
                          <li key={r.id}><strong className="text-foreground">{r.title}</strong>：{r.detail}</li>
                        ))}
                        {detail.sources.business_rules.length === 0 && <li>暂无额外业务规则</li>}
                      </ul>
                    </div>
                  </>
                )}
              </CardContent>
            </Card>
          </div>

          {/* Onboard a brand-new project with zero code */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Plus className="size-4" />
                接入新项目（零代码新增 Project Pack）
              </CardTitle>
              <CardDescription className="text-xs">
                填写新项目的测试环境地址后即自动生成安全白名单与 L0/L1/L2 自治策略，1–2 天即可复用整套巡检与 AI 编译能力。
              </CardDescription>
            </CardHeader>
            <CardContent className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <div>
                <Label htmlFor="new-pack-slug">项目标识（如 ecommerce-v2）</Label>
                <Input id="new-pack-slug" className="mt-1" value={newSlug} onChange={(e) => setNewSlug(e.target.value)} placeholder="my-new-project" />
              </div>
              <div>
                <Label htmlFor="new-pack-name">项目名称</Label>
                <Input id="new-pack-name" className="mt-1" value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="新业务测试项目" />
              </div>
              <div>
                <Label htmlFor="new-pack-web">测试 Web 地址</Label>
                <Input id="new-pack-web" className="mt-1" value={newWebUrl} onChange={(e) => setNewWebUrl(e.target.value)} placeholder="https://test.example.com" />
              </div>
              <div>
                <Label htmlFor="new-pack-api">测试 API 网关</Label>
                <Input id="new-pack-api" className="mt-1" value={newApiUrl} onChange={(e) => setNewApiUrl(e.target.value)} placeholder="https://api-test.example.com" />
              </div>
              <div>
                <Label htmlFor="new-pack-admin">测试运营后台</Label>
                <Input id="new-pack-admin" className="mt-1" value={newAdminUrl} onChange={(e) => setNewAdminUrl(e.target.value)} placeholder="https://admin-test.example.com" />
              </div>
              <div className="flex items-end">
                <Button className="w-full" onClick={() => void handleCreatePack()} disabled={creating}>
                  {creating ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <Plus className="mr-1.5 size-4" />}
                  创建项目配置包
                </Button>
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="ai" className="mt-4 space-y-3">
          <Card className="border-primary/30 bg-muted/20">
            <CardContent className="py-3 text-xs text-muted-foreground leading-relaxed">
              <strong className="text-foreground">多模态视觉模型接入说明（读截图诊断 / AI 探索 / YAML 编译）：</strong>
              ① <strong className="text-foreground">DeepSeek 官方（推荐，直连免代理）</strong>：默认模型 <code className="px-1">deepseek-v4-flash</code>（或 <code className="px-1">deepseek-flash</code>）原生支持多模态读图与 JSON 结构化输出；
              ② <strong className="text-foreground">Google Gemini（原生多模态）</strong>或<strong className="text-foreground">本地 OpenAI 兼容网关</strong>也完全支持随时切换。
            </CardContent>
          </Card>
          <Suspense fallback={<div className="grid min-h-[200px] place-items-center"><Loader2 className="size-6 animate-spin" /></div>}>
            <AiConfigPage />
          </Suspense>
        </TabsContent>

        <TabsContent value="env" className="mt-4 space-y-4">
          {/* Generic Account Pool Leasing & Quarantine Card */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <KeyRound className="size-4 text-primary" />
                测试账号池租约与自动隔离（{selectedSlug}）
              </CardTitle>
              <CardDescription className="text-xs">
                仅登记环境变量/密钥槽位引用（严禁存储明文密码）；每次 L1 写操作自动加独占租约 + 单调 Fencing Token，退出校验失败自动隔离防止串号。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
                <div>
                  <Label htmlFor="acc-role" className="text-xs">角色（user / admin）</Label>
                  <Input id="acc-role" className="mt-1 h-8 text-xs" value={accRole} onChange={(e) => setAccRole(e.target.value)} />
                </div>
                <div>
                  <Label htmlFor="acc-label" className="text-xs">槽位标识</Label>
                  <Input id="acc-label" className="mt-1 h-8 text-xs" value={accLabel} onChange={(e) => setAccLabel(e.target.value)} placeholder="test5-user-01" />
                </div>
                <div>
                  <Label htmlFor="acc-ref" className="text-xs">密钥引用（Secret Ref）</Label>
                  <Input id="acc-ref" className="mt-1 h-8 text-xs" value={accSecretRef} onChange={(e) => setAccSecretRef(e.target.value)} placeholder="${SECRET:CAMEL_USER_TOKEN}" />
                </div>
                <div className="flex items-end">
                  <Button size="sm" className="w-full" onClick={() => void handleRegisterAccount()} disabled={savingAcc}>
                    {savingAcc ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Plus className="mr-1.5 size-3.5" />}
                    登记账号槽位
                  </Button>
                </div>
              </div>

              {accounts.length === 0 ? (
                <p className="rounded border border-dashed py-4 text-center text-xs text-muted-foreground">
                  当前项目包尚未登记测试账号池槽位。
                </p>
              ) : (
                <div className="divide-y rounded-md border">
                  {accounts.map((acc) => (
                    <div key={acc.id} className="flex flex-wrap items-center justify-between gap-2 p-2.5 text-xs">
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold">{acc.account_label}</span>
                          <Badge variant="outline">{acc.role}</Badge>
                          <Badge variant={acc.status === 'FREE' ? 'secondary' : 'outline'}>{acc.status}</Badge>
                          <span className="font-mono text-[11px] text-muted-foreground">token #{acc.fencing_token}</span>
                        </div>
                        <p className="text-muted-foreground">
                          引用：{acc.secret_ref || '未指定'}
                          {acc.quarantine_reason ? ` · 隔离原因：${acc.quarantine_reason}` : ''}
                        </p>
                      </div>
                      {acc.status === 'QUARANTINED' && (
                        <Button size="sm" variant="outline" onClick={() => void handleUnlockAccount(acc)}>
                          人工核对后解除隔离
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          <Suspense fallback={<div className="grid min-h-[200px] place-items-center"><Loader2 className="size-6 animate-spin" /></div>}>
            <EnvironmentPage />
          </Suspense>
        </TabsContent>

        <TabsContent value="integrations" className="mt-4 space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Link2 className="size-4 text-primary" />
                蓝湖数据源连接器（{selectedSlug}）
              </CardTitle>
              <CardDescription className="text-xs">
                原独立 /lanhu-evidence 入口已收口至此；绑定蓝湖项目后，AI 编译工坊可直接勾选已同步的蓝湖需求与画板任务。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div className="flex flex-wrap items-end gap-3">
                <div className="flex-1 min-w-[240px]">
                  <Label htmlFor="lanhu-proj" className="text-xs">关联蓝湖项目名称 / 标识</Label>
                  <Input id="lanhu-proj" className="mt-1 h-8 text-xs" value={lanhuProject} onChange={(e) => setLanhuProject(e.target.value)} placeholder="CamelTv-Sports-16.0" />
                </div>
                <Button size="sm" onClick={() => void handleSaveIntegrations()} disabled={savingInt}>
                  {savingInt ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : null}
                  保存集成配置
                </Button>
              </div>
              <div className="rounded-md border bg-muted/15 p-2.5 space-y-1">
                <p className="font-semibold">已同步的蓝湖解析任务（{lanhuJobs.length}）</p>
                {lanhuJobs.length === 0 ? (
                  <p className="text-muted-foreground">当前项目尚无蓝湖解析任务记录；通过 MCP 同步后将自动出现在 AI 变更编译工坊。</p>
                ) : (
                  <ul className="list-disc pl-4 space-y-0.5 text-muted-foreground">
                    {lanhuJobs.map((j) => <li key={j.id}>#{j.id} {j.name}（{j.status}）</li>)}
                  </ul>
                )}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Bell className="size-4 text-primary" />
                定时巡检失败通知（飞书 / 钉钉 / Webhook）
              </CardTitle>
              <CardDescription className="text-xs">
                后台 APScheduler 每 60 秒自动触发到期的声明式定时巡检；运行结束自动按下方渠道推送结果。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                <div>
                  <Label htmlFor="notif-ch" className="text-xs">推送渠道</Label>
                  <select id="notif-ch" className="mt-1 h-8 w-full rounded-md border bg-background px-2 text-xs" value={notifChannel} onChange={(e) => setNotifChannel(e.target.value)}>
                    <option value="dingtalk_app">钉钉企业内部应用机器人（推荐）</option>
                    <option value="dingtalk">钉钉群自定义 Webhook</option>
                    <option value="feishu">飞书机器人 Webhook</option>
                    <option value="webhook">通用 JSON Webhook</option>
                  </select>
                </div>
                {notifChannel === 'dingtalk_app' ? (
                  <>
                    <div>
                      <Label htmlFor="notif-robot" className="text-xs">Client ID / RobotCode</Label>
                      <Input id="notif-robot" className="mt-1 h-8 text-xs" value={notifRobotCode} onChange={(e) => setNotifRobotCode(e.target.value)} placeholder="例如 dinga9xpzsvjqsrcepju（Secret 由后端 .env 注入）" />
                    </div>
                    <div>
                      <Label htmlFor="notif-uids" className="text-xs">接收人 userId（单聊，逗号分隔）</Label>
                      <Input id="notif-uids" className="mt-1 h-8 text-xs" value={notifUserIds} onChange={(e) => setNotifUserIds(e.target.value)} placeholder="员工 staffId/userId（或下方填群 openConversationId）" />
                    </div>
                    <div className="md:col-span-3">
                      <Label htmlFor="notif-conv" className="text-xs">群 openConversationId（发群时填写，与接收人 userId 二选一）</Label>
                      <Input id="notif-conv" className="mt-1 h-8 text-xs" value={notifConvId} onChange={(e) => setNotifConvId(e.target.value)} placeholder="cidxxxxxxxx（单聊可留空）" />
                    </div>
                  </>
                ) : (
                  <div className="md:col-span-2">
                    <Label htmlFor="notif-url" className="text-xs">Webhook URL</Label>
                    <Input id="notif-url" className="mt-1 h-8 text-xs" value={notifWebhook} onChange={(e) => setNotifWebhook(e.target.value)} placeholder="https://oapi.dingtalk.com/robot/send?access_token=..." />
                  </div>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-4">
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={notifEnabled} onChange={(e) => setNotifEnabled(e.target.checked)} />
                  启用自动推送
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={notifFailOnly} onChange={(e) => setNotifFailOnly(e.target.checked)} />
                  仅在 FAIL / BLOCKED 时告警（避免全绿刷屏）
                </label>
              </div>
              <div className="flex gap-2">
                <Button size="sm" onClick={() => void handleSaveIntegrations()} disabled={savingInt}>保存通知配置</Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void handleTestNotify()}
                  disabled={testingNotify || (notifChannel === 'dingtalk_app' ? !notifUserIds.trim() && !notifConvId.trim() : !notifWebhook.trim())}
                >
                  {testingNotify ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : null}
                  发送测试消息
                </Button>
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="schedule" className="mt-4 space-y-4">
          {/* Native Declarative Pack Scheduler */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Clock className="size-4 text-primary" />
                声明式套件定时巡检（{selectedSlug}）
              </CardTitle>
              <CardDescription className="text-xs">
                L0 只读套件可直接巡检。L1/L2 需确认所选套件与环境。聊天和广告恢复核验需在任务中心指定具体事件。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
                <div>
                  <Label htmlFor="sched-suite" className="text-xs">巡检套件</Label>
                  <select
                    id="sched-suite"
                    className="mt-1 h-8 w-full rounded-md border bg-background px-2 text-xs"
                    value={schedSuiteId}
                    onChange={(e) => {
                      setSchedSuiteId(e.target.value)
                      setSchedConfirm(false)
                    }}
                  >
                    {availableSuites.map((s) => (
                      <option key={s.suite_id} value={s.suite_id}>
                        [{s.risk_level} · {s.environment}] {s.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <Label htmlFor="sched-int" className="text-xs">巡检间隔（分钟）</Label>
                  <Input
                    id="sched-int"
                    type="number"
                    min={5}
                    max={10080}
                    className="mt-1 h-8 text-xs"
                    value={schedInterval}
                    onChange={(e) => {
                      setSchedInterval(Math.max(5, Number(e.target.value) || 60))
                      setSchedConfirm(false)
                    }}
                  />
                </div>
                <div>
                  <Label htmlFor="sched-max" className="text-xs">最大轮次（0=持续巡检）</Label>
                  <Input
                    id="sched-max"
                    type="number"
                    min={0}
                    className="mt-1 h-8 text-xs"
                    value={schedMaxRuns}
                    onChange={(e) => {
                      setSchedMaxRuns(Math.max(0, Number(e.target.value) || 0))
                      setSchedConfirm(false)
                    }}
                  />
                </div>
                <div className="flex flex-col justify-end gap-1">
                  {needsConfirmation && <label className="flex items-center gap-1.5 text-xs">
                    <input type="checkbox" checked={schedConfirm} onChange={(e) => setSchedConfirm(e.target.checked)} />
                    确认 {scheduled?.environment} 环境的 {scheduled?.risk_level} 巡检授权
                  </label>}
                  <Button size="sm" onClick={() => void handleCreateSchedule()} disabled={creatingSched || !canSchedule}>
                    {creatingSched ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Plus className="mr-1.5 size-3.5" />}
                    新建定时巡检
                  </Button>
                </div>
              </div>

              {schedules.length === 0 ? (
                <p className="rounded border border-dashed py-4 text-center text-xs text-muted-foreground">
                  暂无声明式定时巡检任务，请在上方一键创建。
                </p>
              ) : (
                <div className="divide-y rounded-md border">
                  {schedules.map((sc) => (
                    <div key={sc.id} className="flex flex-wrap items-center justify-between gap-2 p-2.5 text-xs">
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold">{sc.name}</span>
                          <Badge variant={sc.enabled ? 'secondary' : 'outline'}>{sc.enabled ? '运行中' : '已暂停'}</Badge>
                          <Badge variant="outline">{sc.risk_level}</Badge>
                        </div>
                        <p className="text-muted-foreground">
                          每 {sc.interval_minutes} 分钟 · 已跑 {sc.total_runs}{sc.max_runs > 0 ? `/${sc.max_runs}` : ''} 次
                          {sc.next_run_at ? ` · 下次：${new Date(sc.next_run_at).toLocaleString()}` : ''}
                        </p>
                      </div>
                      <div className="flex gap-1.5">
                        <Button size="sm" variant="outline" disabled={busySchedId === sc.id} onClick={() => void handleTriggerSchedule(sc)}>
                          <Play className="mr-1 size-3" />
                          立即触发
                        </Button>
                        <Button size="sm" variant="ghost" disabled={busySchedId === sc.id} onClick={() => void handleToggleSchedule(sc)}>
                          {sc.enabled ? <Pause className="mr-1 size-3" /> : <Play className="mr-1 size-3" />}
                          {sc.enabled ? '暂停' : '启用'}
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          <Suspense fallback={<div className="grid min-h-[200px] place-items-center"><Loader2 className="size-6 animate-spin" /></div>}>
            <SchedulePage />
          </Suspense>
        </TabsContent>
      </Tabs>
    </div>
  )
}
