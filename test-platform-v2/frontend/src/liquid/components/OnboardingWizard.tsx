import { useState } from 'react'
import { Check, Compass, Rocket, Search, Shield, Sparkles, X } from 'lucide-react'
import { toast } from 'sonner'
import {
  createReleaseVersion,
  discoverOnboarding,
  runOnboardingPreflight,
  saveOnboardingRules,
  type OnboardingDiscoverResult,
  type OnboardingPreflightResult,
} from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

interface DraftRule {
  id: string
  text: string
  redline: boolean
}

const DEFAULT_RULES: DraftRule[] = [
  { id: 'r1', text: '多账号切换后不得残留上一个用户的会话消息或草稿', redline: true },
  { id: 'r2', text: '首屏可见图片加载成功率 100%，屏外懒加载豁免', redline: false },
  { id: 'r3', text: '涉及 /pay、/refund、/withdraw 的路径禁止自动化写入', redline: true },
]

export function OnboardingWizard({ onComplete }: { onComplete: () => void }) {
  const { activePackSlug, setActiveVersionId } = useLiquidStore()
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [projectName, setProjectName] = useState('新接入业务项目')
  const [versionCode, setVersionCode] = useState('v1.0.0')
  const [pcUrl, setPcUrl] = useState('https://staging.example.org')
  const [h5Url, setH5Url] = useState('https://m-staging.example.org')
  const [apiUrl, setApiUrl] = useState('https://api-staging.example.org')
  const [prodUrl, setProdUrl] = useState('https://www.example.org')
  const [accountSlots, setAccountSlots] = useState('STAGE_USER_A,STAGE_USER_B')

  const [discovering, setDiscovering] = useState(false)
  const [useBrowser, setUseBrowser] = useState(true)
  const [discoverRes, setDiscoverRes] = useState<OnboardingDiscoverResult | null>(null)
  const [rules, setRules] = useState<DraftRule[]>(DEFAULT_RULES)
  const [preflighting, setPreflighting] = useState(false)
  const [preflightRes, setPreflightRes] = useState<OnboardingPreflightResult | null>(null)
  const [finishing, setFinishing] = useState(false)

  const handleDiscover = async () => {
    setDiscovering(true)
    try {
      const res = await discoverOnboarding({ target_url: pcUrl, api_url: apiUrl, use_browser: useBrowser })
      setDiscoverRes(res)
      toast.success(`自动勘探完成（${res.discovery_mode || 'static_html'}）：发现 ${res.discovered_routes.length} 个路由与 ${res.discovered_controls.length} 个控件`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '自动勘探失败')
    } finally {
      setDiscovering(false)
    }
  }

  const handlePreflight = async () => {
    setPreflighting(true)
    try {
      const slots = accountSlots.split(',').map((s) => s.trim()).filter(Boolean)
      const res = await runOnboardingPreflight({
        pack_slug: activePackSlug,
        environment: 'test',
        urls: { web_url: pcUrl, ...(apiUrl ? { api_url: apiUrl } : {}), ...(h5Url ? { h5_url: h5Url } : {}) },
        auth_slots: slots,
        denied_paths: ['/pay', '/withdraw', '/refund'],
      })
      setPreflightRes(res)
      if (res.ok) toast.success('一键体检通过，可进入版本测试工作台')
      else toast.error('体检存在阻断项，请检查地址与安全红线')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '一键体检失败')
    } finally {
      setPreflighting(false)
    }
  }

  const handleFinish = async () => {
    setFinishing(true)
    try {
      const validRules = rules.filter((r) => r.text.trim())
      if (validRules.length > 0) {
        await saveOnboardingRules({
          pack_slug: activePackSlug,
          rules: validRules.map((r) => ({ title: r.text.trim(), detail: r.redline ? '红线规则（接入认知校对）' : '常规业务规则（接入认知校对）', payload: { redline: r.redline } })),
        })
      }
      const created = await createReleaseVersion({ version_code: versionCode.trim() || 'v1.0.0', title: `${versionCode.trim()} · ${projectName.trim()}`, pack_slug: activePackSlug })
      setActiveVersionId(created.id)
      toast.success(`已持久化 ${validRules.length} 条认知规则，版本 ${created.version_code} 就绪`)
      onComplete()
    } catch {
      onComplete()
    } finally {
      setFinishing(false)
    }
  }

  return (
    <section className="mx-auto max-w-4xl">
      <GlassPanel className="space-y-5 p-6 text-xs">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <GlassBadge tone="accent">
              <Sparkles className="size-3.5" aria-hidden="true" />
              <span>资深测试 3 步无痛接入新项目</span>
            </GlassBadge>
            <h1 className="text-xl font-bold tracking-tight">接入多端环境、自动勘探或导入资料、体检全绿即开测</h1>
          </div>
          <GlassButton size="sm" onClick={onComplete}>返回工作台</GlassButton>
        </div>

        <div className="grid grid-cols-3 gap-2">
          {['1. 多端地址与账号池', '2. 自动勘探 / 导入资料', '3. 认知校对与一键体检'].map((title, idx) => {
            const n = idx + 1
            const tone = step === n ? 'var(--lg-accent-soft)' : step > n ? 'var(--lg-success-soft)' : 'var(--lg-surface-subtle)'
            const color = step === n ? 'var(--lg-accent)' : step > n ? 'var(--lg-success)' : 'var(--lg-muted)'
            return (
              <div key={title} className="inline-flex items-center justify-center gap-1 rounded-xl px-3 py-2 text-center font-semibold" style={{ background: tone, color }}>
                {step > n && <Check className="size-3.5" aria-hidden="true" />}
                <span>{title}</span>
              </div>
            )
          })}
        </div>

        {step === 1 && (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block space-y-1"><span className="font-medium">项目名称</span><input value={projectName} onChange={(e) => setProjectName(e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2" /></label>
              <label className="block space-y-1"><span className="font-medium">首个待测版本</span><input value={versionCode} onChange={(e) => setVersionCode(e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2" /></label>
              <label className="block space-y-1"><span className="font-medium">Web PC 测试地址</span><input value={pcUrl} onChange={(e) => setPcUrl(e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" /></label>
              <label className="block space-y-1"><span className="font-medium">H5 / 移动端地址</span><input value={h5Url} onChange={(e) => setH5Url(e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" /></label>
              <label className="block space-y-1"><span className="font-medium">API Base URL</span><input value={apiUrl} onChange={(e) => setApiUrl(e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" /></label>
              <label className="block space-y-1"><span className="font-medium">生产地址（默认严格只读锁）</span><input value={prodUrl} onChange={(e) => setProdUrl(e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" /></label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium">测试账号凭证槽位（逗号分隔环境变量句柄，绝不落明文密码）</span>
              <input value={accountSlots} onChange={(e) => setAccountSlots(e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
            </label>
            <div className="flex justify-end">
              <GlassButton variant="primary" onClick={() => setStep(2)}>下一步：自动勘探 / 导入资料</GlassButton>
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="space-y-4">
            <div className="glass-sub flex flex-wrap items-center justify-between gap-3 rounded-2xl p-4" style={{ borderColor: 'var(--lg-accent)' }}>
              <div className="max-w-xl space-y-1">
                <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-accent)' }}>
                  <Compass className="size-4" aria-hidden="true" />
                  <span>零文档自动勘探测试环境（Site Discovery）</span>
                </div>
                <p className="lg-muted">自动探测核心路由、交互控件选择器与 XHR 接口清单，无需手动整理文档。</p>
                <label className="inline-flex cursor-pointer items-center gap-1.5 font-medium">
                  <input type="checkbox" checked={useBrowser} onChange={(e) => setUseBrowser(e.target.checked)} />
                  <span>启用无头浏览器深度渲染 SPA 路由与实时 XHR</span>
                </label>
              </div>
              <GlassButton variant="primary" onClick={() => void handleDiscover()} disabled={discovering}>
                <Compass className="size-3.5" aria-hidden="true" />
                <span>{discovering ? '勘探中…' : '一键自动勘探环境'}</span>
              </GlassButton>
            </div>
            {discoverRes && (
              <div className="glass-sub rounded-2xl p-3 font-medium" style={{ background: 'var(--lg-success-soft)', color: 'var(--lg-success)' }}>
                勘探完成（HTTP {discoverRes.http_status} · {discoverRes.latency_ms}ms）：发现 {discoverRes.discovered_routes.length} 个路由、
                {discoverRes.discovered_controls.length} 个控件、{discoverRes.discovered_xhr_endpoints.length} 个 XHR 接口。
              </div>
            )}
            <div className="flex items-center justify-between">
              <GlassButton onClick={() => setStep(1)}>上一步</GlassButton>
              <GlassButton variant="primary" onClick={() => setStep(3)}>下一步：AI 认知校对与一键体检</GlassButton>
            </div>
          </div>
        )}

        {step === 3 && (
          <div className="space-y-4">
            <div className="glass-sub space-y-2 rounded-2xl p-4">
              <div className="font-bold">AI 认知校对（可随时纠偏或切换红线）</div>
              {rules.map((r, idx) => (
                <div key={r.id} className="glass-pill flex flex-wrap items-center justify-between gap-2 rounded-xl px-3 py-2">
                  <input
                    aria-label={`认知规则-${idx + 1}`}
                    value={r.text}
                    onChange={(e) => setRules((prev) => prev.map((it) => (it.id === r.id ? { ...it, text: e.target.value } : it)))}
                    className="min-w-[200px] flex-1 bg-transparent focus:outline-none"
                  />
                  <div className="flex items-center gap-1.5">
                    <GlassButton
                      size="sm"
                      onClick={() => setRules((prev) => prev.map((it) => (it.id === r.id ? { ...it, redline: !it.redline } : it)))}
                    >
                      {r.redline && <Shield className="size-3" aria-hidden="true" />}
                      <span>{r.redline ? '红线' : '常规规则'}</span>
                    </GlassButton>
                    <GlassButton size="sm" aria-label="删除规则" onClick={() => setRules((prev) => prev.filter((it) => it.id !== r.id))}>
                      <X className="size-3.5" aria-hidden="true" />
                    </GlassButton>
                  </div>
                </div>
              ))}
            </div>

            <div className="glass-sub space-y-3 rounded-2xl p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="font-bold">接入前四项一键体检（Preflight）</div>
                  <div className="lg-muted">校验多端可达、账号凭证槽位、安全红线与 LLM 连通性。</div>
                </div>
                <GlassButton variant="primary" onClick={() => void handlePreflight()} disabled={preflighting}>
                  <Search className="size-3.5" aria-hidden="true" />
                  <span>{preflighting ? '体检中…' : '立即运行一键体检'}</span>
                </GlassButton>
              </div>
              {preflightRes && (
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {preflightRes.checks.map((c) => (
                    <div key={c.key} className="glass-pill flex items-center justify-between gap-2 rounded-xl px-3 py-2">
                      <span className="font-semibold">{c.title}</span>
                      <GlassBadge tone={c.ok ? 'success' : c.severity === 'BLOCKER' ? 'danger' : 'warning'}>
                        {c.ok ? 'PASS' : c.severity}
                      </GlassBadge>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="flex items-center justify-between">
              <GlassButton onClick={() => setStep(2)}>上一步</GlassButton>
              <GlassButton variant="success" disabled={!preflightRes?.ok || finishing} onClick={() => void handleFinish()}>
                <Rocket className="size-3.5" aria-hidden="true" />
                <span>{finishing ? '创建版本中…' : '体检通过 · 进入版本测试工作台'}</span>
              </GlassButton>
            </div>
          </div>
        )}
      </GlassPanel>
    </section>
  )
}
