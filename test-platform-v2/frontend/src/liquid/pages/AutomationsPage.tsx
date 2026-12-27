import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell, Bot, Clock, Play, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import {
  compileQaCase,
  createQaSchedule,
  fetchCompiledCases,
  fetchQaPackDetail,
  fetchQaSchedules,
  launchQaRun,
  promoteCompiledCase,
  sandboxRunCompiledCase,
  toggleQaSchedule,
} from '@/api/qaAgent'
import { getAutomationPrefs, saveAutomationPrefs } from '../api'
import { AlertWebhookBar } from '../components/AlertWebhookBar'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

export default function AutomationsPage() {
  const queryClient = useQueryClient()
  const { activePackSlug, activeEnvName } = useLiquidStore()
  const [goal, setGoal] = useState('')
  const [yamlDrafts, setYamlDrafts] = useState<Record<string, string>>({})
  const [requiredIds, setRequiredIds] = useState<string[]>([])
  const [alertChannel, setAlertChannel] = useState<'webhook' | 'feishu' | 'dingtalk' | 'slack'>('webhook')
  const [alertWebhook, setAlertWebhook] = useState('')
  const [notifyFailOnly, setNotifyFailOnly] = useState(true)

  const { data: packDetail } = useQuery({
    queryKey: ['liquid-pack-detail', activePackSlug],
    queryFn: ({ signal }) => fetchQaPackDetail(activePackSlug, signal),
    enabled: Boolean(activePackSlug),
    retry: false,
  })
  const { data: compiled = [] } = useQuery({
    queryKey: ['liquid-compiled', activePackSlug],
    queryFn: ({ signal }) => fetchCompiledCases(activePackSlug, signal),
    retry: false,
  })
  const { data: schedules = [] } = useQuery({
    queryKey: ['liquid-schedules', activePackSlug],
    queryFn: ({ signal }) => fetchQaSchedules(activePackSlug, signal),
    retry: false,
  })
  const { data: prefs } = useQuery({
    queryKey: ['liquid-automation-prefs', activePackSlug],
    queryFn: () => getAutomationPrefs(activePackSlug),
    enabled: Boolean(activePackSlug),
    retry: false,
  })

  useEffect(() => {
    if (!prefs) return
    setRequiredIds(prefs.required_suite_ids || [])
    setAlertChannel(prefs.alert_channel || 'webhook')
    setAlertWebhook(prefs.alert_webhook || '')
    setNotifyFailOnly(prefs.notify_on_fail_only ?? true)
  }, [prefs])

  const savePrefsMutation = useMutation({
    mutationFn: (nextIds?: string[]) =>
      saveAutomationPrefs(activePackSlug, {
        required_suite_ids: nextIds ?? requiredIds,
        alert_channel: alertChannel,
        alert_webhook: alertWebhook,
        notify_on_fail_only: notifyFailOnly,
      }),
    onSuccess: (saved) => {
      setRequiredIds(saved.required_suite_ids)
      void queryClient.invalidateQueries({ queryKey: ['liquid-automation-prefs', activePackSlug] })
      toast.success('冒烟必跑与群告警配置已持久化入库')
    },
    onError: (err: Error) => toast.error(err.message || '保存巡检配置失败'),
  })

  const toggleRequiredSuite = (suiteId: string) => {
    const next = requiredIds.includes(suiteId) ? requiredIds.filter((x) => x !== suiteId) : [...requiredIds, suiteId]
    setRequiredIds(next)
    savePrefsMutation.mutate(next)
  }

  const compileMutation = useMutation({
    mutationFn: () => compileQaCase({ pack_slug: activePackSlug, goal: goal.trim(), allow_deterministic_fallback: true }),
    onSuccess: (created) => {
      setGoal('')
      void queryClient.invalidateQueries({ queryKey: ['liquid-compiled', activePackSlug] })
      toast.success(`已生成自然语言自动化草稿（ID: ${created.id.slice(0, 8)}），可微调断言并单步试跑`)
    },
    onError: (err: Error) => toast.error(err.message || '生成自动化用例失败'),
  })

  const trialMutation = useMutation({
    mutationFn: ({ caseId, yaml }: { caseId: string; yaml?: string }) => sandboxRunCompiledCase(caseId, yaml),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ['liquid-compiled', activePackSlug] })
      toast.success(`单步试跑完成：${res.run.outcome}`)
    },
    onError: (err: Error) => toast.error(err.message || '单步试跑失败'),
  })

  const promoteMutation = useMutation({
    mutationFn: ({ caseId, yaml }: { caseId: string; yaml?: string }) =>
      promoteCompiledCase(caseId, { review_note: '人工审核晋升', yaml_override: yaml }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['liquid-compiled', activePackSlug] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-pack-detail', activePackSlug] })
      toast.success('已晋升为正式回归套件')
    },
    onError: (err: Error) => toast.error(err.message || '晋升失败'),
  })

  const runSuiteMutation = useMutation({
    mutationFn: (suiteId: string) =>
      launchQaRun({ pack_slug: activePackSlug, suite_id: suiteId, environment: activeEnvName || 'test' }),
    onSuccess: (run) => toast.success(`回归套件 ${run.suite_id} 已触发（${run.outcome}）`),
    onError: (err: Error) => toast.error(err.message || '触发回归失败'),
  })

  const scheduleMutation = useMutation({
    mutationFn: async (suiteId: string) => {
      const existing = schedules.find((s) => s.suite_id === suiteId)
      if (existing) return toggleQaSchedule(existing.id, !existing.enabled)
      return createQaSchedule({ pack_slug: activePackSlug, suite_id: suiteId, environment: activeEnvName || 'test', interval_minutes: 60 })
    },
    onSuccess: (sched) => {
      void queryClient.invalidateQueries({ queryKey: ['liquid-schedules', activePackSlug] })
      toast.success(`定时巡检 ${sched.suite_id} 已${sched.enabled ? '开启（每 60 分钟）' : '暂停'}`)
    },
    onError: (err: Error) => toast.error(err.message || '更新定时巡检失败'),
  })

  const suites = packDetail?.suites || []

  return (
    <div className="space-y-4 text-xs">
      <GlassPanel className="space-y-3 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Bot className="size-5" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
            <h1 className="text-lg font-bold">自动化用例库（自然语言生成 · 断言微调 · 单步试跑 · 定时巡检）</h1>
          </div>
          <GlassBadge tone="accent">回归套件 {suites.length} · 草稿 {compiled.length}</GlassBadge>
        </div>

        <div className="flex flex-wrap gap-2">
          <input
            aria-label="自然语言生成自动化目标"
            placeholder="输入自然语言场景，如：校验首页可见图片 100% 加载且无 Console 报错"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            className="glass-sub min-w-[260px] flex-1 rounded-full px-4 py-2 text-xs focus:outline-none"
          />
          <GlassButton variant="primary" disabled={!goal.trim() || compileMutation.isPending} onClick={() => compileMutation.mutate()}>
            <Sparkles className="size-3.5" aria-hidden="true" />
            <span>{compileMutation.isPending ? '生成中…' : '自然语言生成自动化用例'}</span>
          </GlassButton>
        </div>

        <AlertWebhookBar
          channel={alertChannel}
          webhook={alertWebhook}
          notifyFailOnly={notifyFailOnly}
          saving={savePrefsMutation.isPending}
          onChannelChange={setAlertChannel}
          onWebhookChange={setAlertWebhook}
          onNotifyFailOnlyChange={setNotifyFailOnly}
          onSave={() => savePrefsMutation.mutate(undefined)}
        />
      </GlassPanel>

      {compiled.length > 0 && (
        <GlassPanel className="space-y-3 p-5">
          <div className="text-sm font-bold">待固化草稿（支持直接微调 YAML 断言并单步试跑）</div>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {compiled.map((c) => {
              const draft = yamlDrafts[c.id] ?? c.yaml_spec
              return (
                <div key={c.id} className="glass-sub space-y-2 rounded-2xl p-3.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold">{c.goal}</span>
                    <GlassBadge tone={c.sandbox_status === 'PASS' ? 'success' : 'warning'}>{c.sandbox_status}</GlassBadge>
                  </div>
                  <textarea
                    aria-label={`断言微调-${c.id}`}
                    rows={4}
                    value={draft}
                    onChange={(e) => setYamlDrafts((prev) => ({ ...prev, [c.id]: e.target.value }))}
                    className="w-full rounded-xl p-2 font-mono focus:outline-none"
                    style={{ background: 'var(--lg-code-bg)' }}
                  />
                  <div className="flex justify-end gap-2">
                    <GlassButton size="sm" disabled={promoteMutation.isPending || c.status === 'PROMOTED'} onClick={() => promoteMutation.mutate({ caseId: c.id, yaml: draft })}>
                      <span>{c.status === 'PROMOTED' ? '已晋升' : '晋升为正式套件'}</span>
                    </GlassButton>
                    <GlassButton variant="primary" size="sm" disabled={trialMutation.isPending} onClick={() => trialMutation.mutate({ caseId: c.id, yaml: draft })}>
                      <Play className="size-3" aria-hidden="true" />
                      <span>保存并试跑</span>
                    </GlassButton>
                  </div>
                </div>
              )
            })}
          </div>
        </GlassPanel>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {suites.map((suite) => {
          const sched = schedules.find((s) => s.suite_id === suite.suite_id)
          const required = requiredIds.includes(suite.suite_id)
          return (
            <GlassPanel key={suite.suite_id} className="space-y-3 p-4">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="text-sm font-bold">{suite.name}</div>
                  <div className="lg-muted mt-0.5 font-mono">{suite.suite_id} · {suite.step_count} 步</div>
                </div>
                <GlassBadge tone={suite.risk_level === 'L0' ? 'success' : 'warning'}>{suite.risk_level}</GlassBadge>
              </div>
              <p className="lg-muted">{suite.description || '标准确定性回归套件'}</p>
              <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-2.5" style={{ borderColor: 'var(--lg-border-outer)' }}>
                <label className="inline-flex cursor-pointer items-center gap-1.5 font-medium">
                  <input type="checkbox" checked={required} onChange={() => toggleRequiredSuite(suite.suite_id)} />
                  <span>版本必跑冒烟</span>
                </label>
                <div className="flex items-center gap-1.5">
                  <GlassButton size="sm" onClick={() => scheduleMutation.mutate(suite.suite_id)}>
                    {sched?.enabled ? <Bell className="size-3" aria-hidden="true" /> : <Clock className="size-3" aria-hidden="true" />}
                    <span>{sched?.enabled ? '巡检告警中' : '开启定时巡检'}</span>
                  </GlassButton>
                  <GlassButton variant="primary" size="sm" onClick={() => runSuiteMutation.mutate(suite.suite_id)}>
                    <Play className="size-3" aria-hidden="true" />
                    <span>单条回归</span>
                  </GlassButton>
                </div>
              </div>
            </GlassPanel>
          )
        })}
      </div>
    </div>
  )
}
