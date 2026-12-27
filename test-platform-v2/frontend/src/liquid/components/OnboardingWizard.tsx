import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Check, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { createEnvironment } from '@/api/environment'
import type { QaPackSummary } from '@/api/qaAgent'
import {
  createReleaseVersion,
  discoverOnboarding,
  runOnboardingPreflight,
  saveOnboardingRules,
  upsertQaPack,
  type ImportedDocResult,
  type OnboardingDiscoverResult,
  type OnboardingPreflightResult,
} from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { OnboardingStep1Config } from './OnboardingStep1Config'
import { OnboardingStep2Discovery } from './OnboardingStep2Discovery'
import { OnboardingStep3Review, type DraftRule } from './OnboardingStep3Review'
import { useLiquidStore } from '../store'

const REDLINE_RE = /\/pay|\/payment|\/recharge|\/withdraw|\/refund|\/transfer|\/delete|\/drop|支付|充值|提现|退款|资金|扣费|越权|串号|删库/i
const DEFAULT_RULES: DraftRule[] = [
  { id: 'r1', text: '多账号切换后不得残留上一个用户的会话消息或草稿', redline: true },
  { id: 'r2', text: '首屏可见图片加载成功率 100%，屏外懒加载豁免', redline: false },
  { id: 'r3', text: '涉及 /pay、/refund、/withdraw 的路径禁止自动化写入', redline: true },
]

function slugifyPackName(name: string): string {
  const ascii = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
  return ascii.length >= 2 ? ascii.slice(0, 48) : `project-${Date.now().toString(36).slice(-6)}`
}

export function OnboardingWizard({ initialPack, onComplete }: { initialPack?: QaPackSummary; onComplete: () => void }) {
  const queryClient = useQueryClient()
  const { setActivePackSlug, setActiveVersionId } = useLiquidStore()
  const testEnv = initialPack?.environments?.test
  const prodEnv = Object.values(initialPack?.environments || {}).find((e) => e.is_production)
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [form, setForm] = useState({
    projectName: initialPack?.display_name || '',
    packSlugInput: initialPack?.slug || '',
    versionCode: 'v1.0.0',
    pcUrl: testEnv?.web_url || '',
    h5Url: '',
    apiUrl: testEnv?.api_url || '',
    prodUrl: prodEnv?.web_url || '',
    accountSlots: 'STAGE_USER_A,STAGE_USER_B',
  })
  const [discovering, setDiscovering] = useState(false)
  const [useBrowser, setUseBrowser] = useState(true)
  const [openApiUrl, setOpenApiUrl] = useState('')
  const [prdText, setPrdText] = useState('')
  const [parsedPrdSnapshot, setParsedPrdSnapshot] = useState('')
  const [discoverRes, setDiscoverRes] = useState<OnboardingDiscoverResult | null>(null)
  const [rules, setRules] = useState<DraftRule[]>(DEFAULT_RULES)
  const [deniedPaths, setDeniedPaths] = useState<string[]>(['/pay', '/withdraw', '/refund', '/delete'])
  const [preflighting, setPreflighting] = useState(false)
  const [preflightRes, setPreflightRes] = useState<OnboardingPreflightResult | null>(null)
  const [finishing, setFinishing] = useState(false)

  const handleDiscover = async () => {
    if (!form.pcUrl.trim()) { toast.error('请先在第 1 步填写 Web PC 测试地址'); return }
    setDiscovering(true)
    try {
      const res = await discoverOnboarding({ target_url: form.pcUrl.trim(), api_url: openApiUrl.trim() || form.apiUrl.trim(), use_browser: useBrowser })
      setDiscoverRes(res)
      toast.success(`自动勘探完成（${res.discovery_mode || 'static_html'}）：发现 ${res.discovered_routes.length} 个路由与 ${res.discovered_controls.length} 个控件`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '自动勘探失败')
    } finally {
      setDiscovering(false)
    }
  }

  const handleDocImported = (doc: ImportedDocResult) => {
    setParsedPrdSnapshot(prdText.trim())
    if (doc.suggested_denied_paths?.length) setDeniedPaths((prev) => Array.from(new Set([...prev, ...doc.suggested_denied_paths])))
    setRules((prev) => {
      const seen = new Set(prev.map((r) => r.text.replace(/^\s*(?:\d+[.)、]|[•\-*])\s*/, '').trim()))
      return [
        ...prev,
        ...doc.rules
          .filter((r) => !seen.has(r.title.replace(/^\s*(?:\d+[.)、]|[•\-*])\s*/, '').trim()))
          .map((r, i) => ({ id: `doc-${Date.now()}-${i}`, text: r.title, redline: Boolean(r.redline || REDLINE_RE.test(r.title)) })),
      ]
    })
  }

  const advanceToStep3 = () => {
    const trimmedPrd = prdText.trim()
    if (trimmedPrd && trimmedPrd !== parsedPrdSnapshot) {
      const importedLines = trimmedPrd.split(/[\n;；]+/).map((s) => s.replace(/^\s*(?:\d+[.)、]|[•\-*])\s*/, '').trim()).filter((s) => s.length >= 2)
      if (importedLines.length > 0) {
        setRules((prev) => {
          const seen = new Set(prev.map((r) => r.text.replace(/^\s*(?:\d+[.)、]|[•\-*])\s*/, '').trim()))
          return [...prev, ...importedLines.filter((ln) => !seen.has(ln)).map((ln, idx) => ({ id: `prd-${Date.now()}-${idx}`, text: ln, redline: REDLINE_RE.test(ln) }))]
        })
      }
    }
    setStep(3)
  }

  const handlePreflight = async () => {
    const urls: Record<string, string> = {}
    if (form.pcUrl.trim()) urls.web_url = form.pcUrl.trim()
    if (form.apiUrl.trim()) urls.api_url = form.apiUrl.trim()
    if (form.h5Url.trim()) urls.h5_url = form.h5Url.trim()
    if (Object.keys(urls).length === 0) { toast.error('请至少填写一个可探测的目标 URL'); return }
    setPreflighting(true)
    try {
      const slots = form.accountSlots.split(',').map((s) => s.trim()).filter(Boolean)
      const res = await runOnboardingPreflight({ environment: 'test', urls, auth_slots: slots, denied_paths: deniedPaths })
      setPreflightRes(res)
      if (res.ok) toast.success('一键体检通过，可创建专属配置包并进入工作台')
      else toast.error('体检存在阻断项，请核对目标地址可达性与安全红线')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '一键体检失败')
    } finally {
      setPreflighting(false)
    }
  }

  const handleFinish = async () => {
    setFinishing(true)
    try {
      const displayName = form.projectName.trim() || '新接入业务项目'
      const slug = slugifyPackName(form.packSlugInput.trim() || displayName)
      const origins = Array.from(new Set([form.pcUrl, form.h5Url, form.apiUrl, form.prodUrl].map((u) => { try { return u.trim() ? new URL(u.trim()).origin : '' } catch { return '' } }).filter(Boolean)))
      const slots = form.accountSlots.split(',').map((s) => s.trim()).filter(Boolean)
      await upsertQaPack({
        slug,
        display_name: displayName,
        description: `通过 3 步向导接入（首测版本 ${form.versionCode.trim() || 'v1.0.0'}）`,
        platforms: ['web', 'h5', 'api'],
        environments: {
          test: { name: 'test', is_production: false, web_url: form.pcUrl.trim(), api_url: form.apiUrl.trim() },
          ...(form.prodUrl.trim() ? { prod: { name: 'prod', is_production: true, prod_write_mode: 'STRICT_READONLY', web_url: form.prodUrl.trim() } } : {}),
        },
        target_boundary: { allowed_origins: origins, denied_paths: deniedPaths },
        auth_profiles: slots.map((slot) => ({ name: slot.toLowerCase(), kind: 'http_login', secret_ref: `\${SECRET:${slot}}` })),
      })
      const validRules = rules.filter((r) => r.text.trim())
      if (validRules.length > 0) {
        await saveOnboardingRules({
          pack_slug: slug,
          rules: validRules.map((r) => ({ title: r.text.trim(), detail: r.redline ? '红线规则（接入认知校对）' : '常规业务规则（接入认知校对）', payload: { redline: r.redline } })),
        })
      }
      const created = await createReleaseVersion({ version_code: form.versionCode.trim() || 'v1.0.0', title: displayName, pack_slug: slug })
      if (form.pcUrl.trim()) {
        await createEnvironment({ name: `${displayName} Test`, env_type: 'test', base_url: form.pcUrl.trim(), description: '3 步向导自动创建' }).catch(() => undefined)
        void queryClient.invalidateQueries({ queryKey: ['liquid-environments'] })
      }
      await queryClient.refetchQueries({ queryKey: ['liquid-qa-packs'] })
      setActivePackSlug(slug)
      setActiveVersionId(created.id)
      void queryClient.invalidateQueries({ queryKey: ['liquid-versions'] })
      toast.success(`已创建专属配置包 ${slug}，版本 ${created.version_code} 就绪`)
      onComplete()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '完成项目接入失败')
    } finally {
      setFinishing(false)
    }
  }

  return (
    <section className="mx-auto max-w-4xl">
      <GlassPanel className="space-y-5 p-6 text-xs">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <GlassBadge tone="accent"><Sparkles className="size-3.5" aria-hidden="true" /><span>资深测试 3 步无痛接入新项目</span></GlassBadge>
            <h1 className="text-xl font-bold tracking-tight">接入多端环境、自动勘探或导入资料、体检全绿即开测</h1>
          </div>
          <GlassButton size="sm" onClick={onComplete}>关闭向导</GlassButton>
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
          <OnboardingStep1Config
            {...form}
            isPrefilled={Boolean(initialPack)}
            onChange={(field, value) => setForm((prev) => ({ ...prev, [field]: value }))}
            onResetBlank={() => setForm((prev) => ({ ...prev, projectName: '', packSlugInput: '', pcUrl: '', h5Url: '', apiUrl: '', prodUrl: '' }))}
            onNext={() => setStep(2)}
          />
        )}

        {step === 2 && (
          <OnboardingStep2Discovery
            useBrowser={useBrowser}
            discovering={discovering}
            discoverRes={discoverRes}
            openApiUrl={openApiUrl}
            prdText={prdText}
            onUseBrowserChange={setUseBrowser}
            onOpenApiUrlChange={setOpenApiUrl}
            onPrdTextChange={setPrdText}
            onDocImported={handleDocImported}
            onDiscover={() => void handleDiscover()}
            onPrev={() => setStep(1)}
            onNext={advanceToStep3}
          />
        )}

        {step === 3 && (
          <OnboardingStep3Review
            rules={rules}
            preflighting={preflighting}
            preflightRes={preflightRes}
            finishing={finishing}
            onUpdateRule={(id, text) => setRules((prev) => prev.map((it) => (it.id === id ? { ...it, text } : it)))}
            onToggleRedline={(id) => setRules((prev) => prev.map((it) => (it.id === id ? { ...it, redline: !it.redline } : it)))}
            onRemoveRule={(id) => setRules((prev) => prev.filter((it) => it.id !== id))}
            onPreflight={() => void handlePreflight()}
            onPrev={() => setStep(2)}
            onFinish={() => void handleFinish()}
          />
        )}
      </GlassPanel>
    </section>
  )
}
