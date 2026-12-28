import { useProjectActions } from '../projectAccess'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { Check, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import { useAuthStore } from '@/stores/auth'
import type { QaPackSummary } from '@/api/qaAgent'
import {
  completeOnboarding,
  discoverOnboarding,
  runOnboardingPreflight,
  type ImportedDocResult,
  type OnboardingDiscoverResult,
  type OnboardingPreflightResult,
} from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { OnboardingStep1Config } from './OnboardingStep1Config'
import { OnboardingStep2Discovery } from './OnboardingStep2Discovery'
import { OnboardingStep3Review, type DraftRule } from './OnboardingStep3Review'
import { useLiquidStore } from '../store'

function slugifyPackName(name: string): string {
  const ascii = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
  return ascii.length >= 2 ? ascii.slice(0, 48) : `project-${Date.now().toString(36).slice(-6)}`
}

export function OnboardingWizard({ initialPack, onComplete }: { initialPack?: QaPackSummary; onComplete: () => void }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { setActivePackSlug, activeVersionId, setActiveVersionId } = useLiquidStore()
  const [editing, setEditing] = useState(Boolean(initialPack))
  const project = useAuthStore((s) => s.projects?.find((p) => p.id === s.currentProjectId))
  const testEnv = initialPack?.environments?.test
  const prodEnv = Object.values(initialPack?.environments || {}).find((e) => e.is_production)
  const { private_targets: canAllowPrivate } = useProjectActions()
  const [privateRequested, setAllowPrivate] = useState(Boolean(testEnv?.api_pin_digest || initialPack?.target_boundary?.allow_private_cidrs?.length))
  const allowPrivate = canAllowPrivate && privateRequested
  const [generated] = useState(() => slugifyPackName(''))
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [form, setForm] = useState({
    projectName: initialPack?.display_name || '',
    packSlugInput: initialPack?.slug || '',
    versionCode: initialPack ? '' : 'v1.0.0',
    pcUrl: testEnv?.web_url || '',
    h5Url: testEnv?.extra_urls?.h5_url || '',
    apiUrl: testEnv?.api_url || '',
    adminUrl: testEnv?.admin_url || '',
    prodUrl: prodEnv?.web_url || '',
    bearerToken: '',
  })
  const [discovering, setDiscovering] = useState(false)
  const [useBrowser, setUseBrowser] = useState(true)
  const [openApiUrl, setOpenApiUrl] = useState('')
  const [prdText, setPrdText] = useState('')
  const [uploadedName, setUploadedName] = useState('')
  const [doc, setDoc] = useState<ImportedDocResult | null>(null)
  const [discoverRes, setDiscoverRes] = useState<OnboardingDiscoverResult | null>(null)
  const [rules, setRules] = useState<DraftRule[]>([])
  const deniedPaths = Array.from(new Set(['/pay', '/withdraw', '/refund', '/delete',
    ...(editing ? initialPack?.target_boundary?.denied_paths || [] : []), ...(doc?.suggested_denied_paths || [])]))
  const urls = Object.fromEntries(Object.entries({
    web_url: form.pcUrl.trim(), h5_url: form.h5Url.trim(), api_url: form.apiUrl.trim(), admin_url: form.adminUrl.trim(),
  }).filter(([, url]) => url))
  const savedProbe = testEnv?.api_url === urls.api_url ? testEnv?.api_probe_path : ''
  const [probe, setProbe] = useState<string>()
  const probes = [...new Set([
    ...(savedProbe ? [savedProbe] : []),
    ...(doc?.endpoints.filter(e => e.method === 'GET' && !e.redline && /^\/[a-zA-Z0-9_./~-]+$/.test(e.path)
      && !e.path.includes('..') && !e.path.includes('//')).map(e => e.path) ?? []),
  ])]
  const selected = probe ?? savedProbe ?? ''
  const probePath = probes.includes(selected) ? selected : ''
  const [preflighting, setPreflighting] = useState(false)
  const [preflightRes, setPreflightRes] = useState<OnboardingPreflightResult | null>(null)
  const [finishing, setFinishing] = useState(false)

  const handleDiscover = async () => {
    if (!form.pcUrl.trim()) { toast.error('请先在第 1 步填写 Web PC 测试地址'); return }
    setDiscovering(true)
    try {
      const res = await discoverOnboarding({ target_url: form.pcUrl.trim(), api_url: form.apiUrl.trim(), allow_private: allowPrivate, admin_url: form.adminUrl.trim(), use_browser: useBrowser })
      setDiscoverRes(res)
      toast.success(`自动勘探完成：发现 ${res.discovered_routes.length} 个路由与 ${res.discovered_controls.length} 个控件`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '自动勘探失败')
    } finally { setDiscovering(false) }
  }

  const resetMaterials = () => {
    setDoc(null)
    setRules([])
    setPreflightRes(null)
  }

  const handleDocImported = (res: ImportedDocResult) => {
    setProbe(undefined)
    setDoc(res)
    setRules(res.rules.map((r) => ({
      id: r.id, text: r.kind === 'requirement' ? r.detail : r.title,
      redline: r.redline, source: r.source_name,
    })))
    setPreflightRes(null)
  }

  const handlePreflight = async () => {
    setPreflighting(true)
    setPreflightRes(null)
    try {
      const result = await runOnboardingPreflight({
        urls, pack_slug: editing ? initialPack?.slug : undefined, environment: 'test',
        denied_paths: deniedPaths, allow_private: allowPrivate, api_probe_path: probePath || (savedProbe ? '' : undefined),
      })
      setPreflightRes(result)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '预检失败')
    } finally { setPreflighting(false) }
  }

  const handleFinish = async () => {
    if (!preflightRes?.ok || finishing) return
    const { user, currentProjectId } = useAuthStore.getState()
    const stillCurrent = () => {
      const now = useAuthStore.getState()
      return now.user?.id === user?.id && now.currentProjectId === currentProjectId
    }
    const slug = form.packSlugInput.trim() || (/[a-z0-9]{2}/i.test(form.projectName) ? slugifyPackName(form.projectName) : generated)
    const material = new Map(doc?.rules.map((r) => [r.id, r]))
    setFinishing(true)
    try {
      const { version, counts } = await completeOnboarding({
        mode: editing ? 'supplement' : 'create', slug, display_name: form.projectName.trim(), urls,
        version_code: form.versionCode.trim(), version_id: editing ? activeVersionId || undefined : undefined,
        api_probe_path: probePath || (savedProbe ? '' : undefined), prod_url: form.prodUrl.trim(), allow_private: allowPrivate, denied_paths: deniedPaths,
        bearer_token: form.bearerToken.trim() || undefined, documents: doc?.documents || [],
        endpoints: doc?.endpoints || [], routes: discoverRes?.discovered_routes || [],
        controls: discoverRes?.discovered_controls || [], xhr_hints: discoverRes?.discovered_xhr_endpoints || [],
        rules: rules.map((r) => {
          const origin = material.get(r.id)
          const text = r.text.trim()
          return { ...origin, id: r.id, redline: r.redline, title: text.slice(0, 220),
            detail: origin?.title === text ? origin.detail || text : text }
        }),
      })
      if (!stillCurrent()) return
      await Promise.all(['liquid-qa-packs', 'liquid-versions', 'liquid-environments', 'liquid-pack-detail']
        .map((key) => queryClient.invalidateQueries({ queryKey: [key] })))
      if (!stillCurrent()) return
      setActivePackSlug(slug)
      setActiveVersionId(version.id)
      toast.success(`已保存 ${slug} · ${version.version_code}，共 ${counts.endpoints} 个接口、${counts.rules} 条资料`)
      onComplete()
      navigate('/v3/version')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存失败，可保留当前输入重试')
    } finally { setFinishing(false) }
  }

  return (
    <section className="mx-auto max-w-4xl">
      <GlassPanel className="space-y-5 p-6 text-xs">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <GlassBadge tone="accent"><Sparkles className="size-3.5" aria-hidden="true" /><span>{editing ? '补充导入资料与重新勘探' : '在当前项目新建配置包'}</span></GlassBadge>
            <h1 className="text-xl font-bold tracking-tight">接入测试环境与业务资料</h1>
            <p className="lg-muted">当前平台项目 {project?.name || project?.id}。同一项目可包含多个配置包。
              <button className="underline" onClick={() => { onComplete(); navigate('/my-projects') }}>创建或切换独立项目</button>
            </p>
          </div>
          <GlassButton size="sm" onClick={onComplete}>关闭向导</GlassButton>
        </div>
        <div className="grid grid-cols-3 gap-2">
          {['1. 测试地址与认证', '2. 自动勘探 / 导入资料', '3. 认知校对与一键体检'].map((title, idx) => {
            const n = idx + 1
            return (
              <div key={title} className="inline-flex items-center justify-center gap-1 rounded-xl px-3 py-2 text-center font-semibold" style={{ background: step === n ? 'var(--lg-accent-soft)' : step > n ? 'var(--lg-success-soft)' : 'var(--lg-surface-subtle)', color: step === n ? 'var(--lg-accent)' : step > n ? 'var(--lg-success)' : 'var(--lg-muted)' }}>
                {step > n && <Check className="size-3.5" aria-hidden="true" />}<span>{title}</span>
              </div>
            )
          })}
        </div>
        {step === 1 && <OnboardingStep1Config {...form} isPrefilled={editing} allowPrivate={allowPrivate}
          onPrivate={(value) => { setAllowPrivate(value); setDiscoverRes(null); resetMaterials() }}
          onChange={(field, value) => {
            setForm((prev) => ({ ...prev, [field]: value }))
            if (field.endsWith('Url')) setDiscoverRes(null)
            setPreflightRes(null)
          }}
          onResetBlank={() => {
            setEditing(false); setAllowPrivate(false); setDiscoverRes(null); resetMaterials()
            setPrdText(''); setOpenApiUrl(''); setUploadedName('')
            setForm({ projectName: '', packSlugInput: '', versionCode: 'v1.0.0', pcUrl: '', h5Url: '',
              apiUrl: '', adminUrl: '', prodUrl: '', bearerToken: '' })
          }} onNext={() => setStep(2)} />}
        {step === 2 && <OnboardingStep2Discovery useBrowser={useBrowser} discovering={discovering}
          importedDoc={doc} uploadedName={uploadedName} onUploadName={setUploadedName} allowPrivate={allowPrivate}
          hasWeb={Boolean(form.pcUrl.trim())} discoverRes={discoverRes} openApiUrl={openApiUrl} prdText={prdText}
          onUseBrowserChange={setUseBrowser}
          onOpenApiUrlChange={(value) => { setOpenApiUrl(value); resetMaterials() }}
          onPrdTextChange={(value) => { setPrdText(value); resetMaterials() }}
          onDocImported={handleDocImported} onDiscover={() => void handleDiscover()}
          onPrev={() => setStep(1)} onNext={() => setStep(3)} />}
        {step === 3 && form.apiUrl && probes.length > 0 && <label className="block min-w-0 space-y-1">
          <span>API 预检路径（根路径无响应时选择无需登录的只读接口）</span>
          <select aria-label="API 预检路径" className="glass-sub w-full rounded-lg p-2" value={probePath}
            disabled={preflighting || finishing} onChange={e => { setProbe(e.target.value); setPreflightRes(null) }}>
            <option value="">使用 API 基础地址</option>
            {probes.map(path => <option value={path} key={path}>GET {path}</option>)}
          </select>
          <span className="block lg-muted text-xs">只验证该入口能否响应，不携带凭据或参数。实际业务字段将在任务中核对。</span>
        </label>}
        {step === 3 && doc?.documents?.map((item) => (
          <p key={item.digest + item.filename} className="lg-muted break-all">
            {item.filename} · {item.rules} 条资料 · {item.endpoints} 个接口 · {item.digest.slice(0, 12)}
          </p>
        ))}
        {step === 3 && <OnboardingStep3Review rules={rules} preflighting={preflighting} preflightRes={preflightRes} finishing={finishing} onUpdateRule={(id, text) => setRules((prev) => prev.map((it) => (it.id === id ? { ...it, text } : it)))} onToggleRedline={(id) => setRules((prev) => prev.map((it) => (it.id === id ? { ...it, redline: !it.redline } : it)))} onRemoveRule={(id) => setRules((prev) => prev.filter((it) => it.id !== id))} onPreflight={() => void handlePreflight()} onPrev={() => setStep(2)} onFinish={() => void handleFinish()} />}
      </GlassPanel>
    </section>
  )
}
