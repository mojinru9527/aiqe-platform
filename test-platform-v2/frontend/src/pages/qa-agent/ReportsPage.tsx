import { lazy, Suspense, useEffect, useRef, useState } from 'react'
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
import {
  AlertTriangle,
  BrainCircuit,
  Bug,
  CheckCircle2,
  Download,
  Eye,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Zap,
} from '@/lib/icons'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import {
  applyQaSelfHeal,
  createDefectFromQaRun,
  crystallizeQaExplore,
  diagnoseQaRun,
  exportQaRunMarkdown,
  fetchQaRunDetail,
  fetchQaRuns,
  markQaKnownIssue,
  proposeQaSelfHeal,
  qaArtifactUrl,
  retestQaRun,
  type QaDiagnosis,
  type QaRunCase,
  type QaRunRecord,
} from '@/api/qaAgent'

import { BusinessChecks } from './BusinessChecks'

const LegacyDefectPage = lazy(() => import('@/pages/defect'))

const OUTCOME_BADGE: Record<string, string> = {
  PASS: 'bg-status-success-muted text-status-success',
  FAIL: 'bg-status-danger-muted text-status-danger',
  BLOCKED: 'bg-status-warning-muted text-status-warning',
  PARTIAL: 'bg-status-warning-muted text-status-warning',
  CANCELED: 'bg-muted text-muted-foreground',
}

function PatrolDetailPanel({ item }: { item: QaRunCase }) {
  const [onlyFailed, setOnlyFailed] = useState(false)
  const detail = item.detail
  if (!detail) return null

  // 1. Admin 66 menus table
  if (item.kind === 'admin_menu_patrol' && Array.isArray(detail.items)) {
    const rows = detail.items as Array<{
      domain_id: string
      domain_name: string
      menu_name: string
      http_status: number
      business_code?: unknown
      status: string
      error?: string
    }>
    const visible = onlyFailed ? rows.filter((r) => r.status !== 'PASS') : rows
    return (
      <div className="mt-2 space-y-2 rounded-md border bg-muted/15 p-2.5">
        <div className="flex items-center justify-between text-xs">
          <span className="font-semibold">
            运营后台菜单巡检明细（总 {rows.length} 项 · 失败 {rows.filter((r) => r.status !== 'PASS').length} 项）
          </span>
          <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => setOnlyFailed((v) => !v)}>
            {onlyFailed ? '显示全部菜单' : '仅看失败菜单'}
          </Button>
        </div>
        <div className="max-h-64 overflow-auto">
          <table className="w-full text-left text-[11px]">
            <thead className="border-b text-muted-foreground">
              <tr>
                <th className="py-1 pr-2">域</th>
                <th className="py-1 pr-2">菜单</th>
                <th className="py-1 pr-2">HTTP</th>
                <th className="py-1 pr-2">业务码</th>
                <th className="py-1 pr-2">状态</th>
                <th className="py-1">说明</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {visible.map((m, i) => (
                <tr key={`${m.domain_id}-${m.menu_name}-${i}`}>
                  <td className="py-1 pr-2 font-mono">{m.domain_id}</td>
                  <td className="py-1 pr-2">{m.menu_name}</td>
                  <td className="py-1 pr-2">{m.http_status}</td>
                  <td className="py-1 pr-2 font-mono">{m.business_code != null ? String(m.business_code) : '—'}</td>
                  <td className="py-1 pr-2">
                    <Badge variant={m.status === 'PASS' ? 'secondary' : 'outline'} className="text-[10px]">
                      {m.status}
                    </Badge>
                  </td>
                  <td className="py-1 text-status-danger break-all">{m.error || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    )
  }

  // 2. Multi-site x i18n matrix
  if (item.kind === 'matrix_patrol' && Array.isArray(detail.rows)) {
    const rows = detail.rows as Array<{
      node: string
      site_key: string
      locale: string
      http_status: number
      title: string
      rtl_ok: boolean
      undefined_iframe: boolean
      status: string
      error?: string
    }>
    const visible = onlyFailed ? rows.filter((r) => r.status !== 'PASS') : rows
    return (
      <div className="mt-2 space-y-2 rounded-md border bg-muted/15 p-2.5">
        <div className="flex items-center justify-between text-xs">
          <span className="font-semibold">
            多站多语言巡检矩阵（共 {rows.length} 组合 · 异常 {rows.filter((r) => r.status !== 'PASS').length} 项）
          </span>
          <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => setOnlyFailed((v) => !v)}>
            {onlyFailed ? '显示全部组合' : '仅看异常项'}
          </Button>
        </div>
        <div className="max-h-64 overflow-auto">
          <table className="w-full text-left text-[11px]">
            <thead className="border-b text-muted-foreground">
              <tr>
                <th className="py-1 pr-2">站点</th>
                <th className="py-1 pr-2">语言</th>
                <th className="py-1 pr-2">HTTP</th>
                <th className="py-1 pr-2">RTL / Iframe</th>
                <th className="py-1 pr-2">状态</th>
                <th className="py-1">标题 / 错误</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {visible.map((r, i) => (
                <tr key={`${r.site_key}-${r.locale}-${i}`}>
                  <td className="py-1 pr-2 font-mono">{r.site_key}</td>
                  <td className="py-1 pr-2">{r.locale}</td>
                  <td className="py-1 pr-2">{r.http_status}</td>
                  <td className="py-1 pr-2 space-x-1">
                    {!r.rtl_ok && <Badge variant="outline" className="text-[10px] text-status-danger">RTL缺失</Badge>}
                    {r.undefined_iframe && <Badge variant="outline" className="text-[10px] text-status-danger">undefined iframe</Badge>}
                    {r.rtl_ok && !r.undefined_iframe && <span className="text-muted-foreground">正常</span>}
                  </td>
                  <td className="py-1 pr-2">
                    <Badge variant={r.status === 'PASS' ? 'secondary' : 'outline'} className="text-[10px]">{r.status}</Badge>
                  </td>
                  <td className="py-1 break-all">{r.error ? <span className="text-status-danger">{r.error}</span> : r.title || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    )
  }

  // 3. Ads compliance breakdown
  if (item.kind === 'ads_compliance') {
    const broken = (detail.broken_assets as string[]) ?? []
    const forbidden = (detail.forbidden_hits as string[]) ?? []
    const occluded = (detail.occluded_hits as string[]) ?? []
    return (
      <div className="mt-2 grid grid-cols-1 gap-2 rounded-md border bg-muted/15 p-2.5 text-xs sm:grid-cols-3">
        <div>
          <p className="font-semibold">失效广告素材</p>
          <p className={broken.length ? 'text-status-danger' : 'text-status-success'}>{broken.length} 项</p>
        </div>
        <div>
          <p className="font-semibold">黑名单/违规弹窗命中</p>
          <p className={forbidden.length ? 'text-status-danger' : 'text-status-success'}>{forbidden.length} 项</p>
        </div>
        <div>
          <p className="font-semibold">核心按钮被遮挡</p>
          <p className={occluded.length ? 'text-status-danger' : 'text-status-success'}>{occluded.length} 项</p>
        </div>
      </div>
    )
  }

  // 4. Cross-end consistency comparisons
  if (item.kind === 'cross_end_check' && Array.isArray(detail.comparisons)) {
    const comps = detail.comparisons as Array<{ field: string; left: unknown; right: unknown; status: string }>
    return (
      <div className="mt-2 rounded-md border bg-muted/15 p-2.5 text-[11px]">
        <p className="mb-1.5 font-semibold text-xs">跨端字段对账明细</p>
        <table className="w-full text-left">
          <thead className="border-b text-muted-foreground">
            <tr>
              <th className="py-1 pr-2">字段</th>
              <th className="py-1 pr-2">源端值</th>
              <th className="py-1 pr-2">目标端值</th>
              <th className="py-1">结论</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {comps.map((c, i) => (
              <tr key={i}>
                <td className="py-1 pr-2 font-mono">{c.field}</td>
                <td className="py-1 pr-2 break-all">{JSON.stringify(c.left)}</td>
                <td className="py-1 pr-2 break-all">{JSON.stringify(c.right)}</td>
                <td className="py-1"><Badge variant="outline" className="text-[10px]">{c.status}</Badge></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )
  }

  // 5. Real mobile device client evidence & viewport layout checks
  const clientEv = detail.client_evidence as Record<string, unknown> | undefined
  const mobileChecks = detail.mobile_checks as Record<string, unknown> | undefined
  if (clientEv || (mobileChecks && Object.keys(mobileChecks).length > 0)) {
    const isReal = Boolean(clientEv?.real_device)
    const overflow = Boolean(mobileChecks?.horizontal_overflow)
    return (
      <div className="mt-2 rounded-md border bg-muted/15 p-2.5 text-[11px] space-y-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-xs">客户端执行证据</span>
          <Badge variant={isReal ? 'default' : 'secondary'} className="text-[10px]">
            {isReal ? '真机实测' : '桌面浏览器'}
          </Badge>
          {clientEv?.device_model ? <span>{String(clientEv.device_model)}</span> : null}
          {clientEv?.os_version ? <span className="text-muted-foreground">{String(clientEv.os_version)}</span> : null}
          {clientEv?.browser_name ? (
            <span className="text-muted-foreground">
              {String(clientEv.browser_name)} {String(clientEv.browser_version || '')}
            </span>
          ) : null}
        </div>
        {mobileChecks && Object.keys(mobileChecks).length > 0 && (
          <div className="flex flex-wrap items-center gap-2 text-muted-foreground">
            <span>
              视口 {String(mobileChecks.viewport_width ?? '-')}×{String(mobileChecks.viewport_height ?? '-')}
            </span>
            <span>scrollWidth={String(mobileChecks.scroll_width ?? '-')}</span>
            <span>DPR={String(mobileChecks.device_pixel_ratio ?? '-')}</span>
            <Badge variant={overflow ? 'destructive' : 'outline'} className="text-[10px]">
              {overflow ? `横向溢出 +${String(mobileChecks.overflow_px ?? 0)}px` : '无水平溢出'}
            </Badge>
          </div>
        )}
      </div>
    )
  }

  return null
}

export default function ReportsPage() {
  useDocumentTitle('报告与缺陷 · AI 测试 Agent')
  const [searchParams, setSearchParams] = useSearchParams()
  const [tab, setTab] = useState(searchParams.get('tab') || 'reports')
  const [runs, setRuns] = useState<QaRunRecord[]>([])
  const [selectedId, setSelectedId] = useState(searchParams.get('runId') || '')
  const [detail, setDetail] = useState<QaRunRecord | null>(null)
  const reportRequest = useRef<AbortController | null>(null)
  const [loading, setLoading] = useState(true)
  const [diagnosing, setDiagnosing] = useState(false)
  const [diagnosis, setDiagnosis] = useState<QaDiagnosis | null>(null)
  const [defectTitle, setDefectTitle] = useState('')
  const [defectSeverity, setDefectSeverity] = useState('P1')
  const [defectDesc, setDefectDesc] = useState('')
  const [confirmDefect, setConfirmDefect] = useState(false)
  const [submittingDefect, setSubmittingDefect] = useState(false)

  // Crystallize exploration & Markdown export
  const [crystallizing, setCrystallizing] = useState(false)
  const [crystallizedYaml, setCrystallizedYaml] = useState<string | null>(null)
  const [exportingMd, setExportingMd] = useState(false)

  // Locator self-heal state
  const [healCaseId, setHealCaseId] = useState('')
  const [healOldSel, setHealOldSel] = useState('')
  const [healNewSel, setHealNewSel] = useState('')
  const [healRationale, setHealRationale] = useState('')
  const [proposingHeal, setProposingHeal] = useState(false)
  const [healing, setHealing] = useState(false)
  const [healResult, setHealResult] = useState<{ diff: string; adopted: boolean; verification_outcome?: string } | null>(null)

  // Retest & Mark-as-Known-Issue state
  const [retesting, setRetesting] = useState(false)
  const [markingCaseId, setMarkingCaseId] = useState<string | null>(null)

  const syncDiagnosis = (diag: QaDiagnosis | null, runDetail?: QaRunRecord | null) => {
    setDiagnosis(diag)
    setHealResult(null)
    setCrystallizedYaml(null)
    if (runDetail) {
      const firstFailed = runDetail.cases.find((c) => c.outcome !== 'PASS') ?? runDetail.cases[0]
      setHealCaseId(firstFailed?.case_id ?? '')
    }
    if (diag?.defect_draft) {
      setDefectTitle(diag.defect_draft.title)
      setDefectSeverity(diag.defect_draft.severity || 'P1')
      setDefectDesc(diag.defect_draft.description)
      setConfirmDefect(false)
    }
  }

  const loadRuns = async () => {
    reportRequest.current?.abort()
    const controller = new AbortController()
    reportRequest.current = controller
    const { signal } = controller
    setLoading(true)
    try {
      const list = await fetchQaRuns({ limit: 40 }, signal)
      if (signal.aborted) return
      setRuns(list)
      const target = selectedId || list[0]?.id || ''
      if (target) {
        setSelectedId(target)
        const full = list.find(r => r.id === target) ?? await fetchQaRunDetail(target, signal)
        if (signal.aborted) return
        setDetail(full)
        syncDiagnosis(full.diagnosis ?? null, full)
      }
    } catch (err) {
      if (!signal.aborted) toast.error(err instanceof Error ? err.message : '加载报告失败')
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }

  useEffect(() => {
    void loadRuns()
    return () => reportRequest.current?.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const selectRun = async (runId: string) => {
    reportRequest.current?.abort()
    const controller = new AbortController()
    reportRequest.current = controller
    const { signal } = controller
    setLoading(false)
    setSelectedId(runId)
    setDetail(null)
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set('runId', runId)
      return next
    })
    try {
      const full = await fetchQaRunDetail(runId, signal)
      if (signal.aborted) return
      setDetail(full)
      syncDiagnosis(full.diagnosis ?? null, full)
    } catch (err) {
      if (!signal.aborted) toast.error(err instanceof Error ? err.message : '加载运行详情失败')
    }
  }

  const handleDiagnose = async () => {
    if (!detail) return
    setDiagnosing(true)
    try {
      const diag = await diagnoseQaRun(detail.id)
      syncDiagnosis(diag, detail)
      toast.success(
        diag.model_meta?.multimodal_used
          ? `多模态诊断完成（已分析 ${diag.model_meta.screenshot_count ?? 1} 张截图）`
          : '故障归因诊断完成',
      )
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '故障诊断失败')
    } finally {
      setDiagnosing(false)
    }
  }

  const handleCrystallize = async () => {
    if (!detail) return
    setCrystallizing(true)
    try {
      const res = await crystallizeQaExplore(detail.id, { save_to_pack: true })
      setCrystallizedYaml(res.yaml)
      toast.success(`已将探索路径沉淀为回归套件：${res.name}（${res.suite_id}）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '探索路径沉淀失败')
    } finally {
      setCrystallizing(false)
    }
  }

  const handleExportMarkdown = async () => {
    if (!detail) return
    setExportingMd(true)
    try {
      const res = await exportQaRunMarkdown(detail.id)
      const blob = new Blob([res.markdown], { type: 'text/markdown;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = res.filename
      a.click()
      URL.revokeObjectURL(url)
      toast.success(`已导出验收报告：${res.filename}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '导出 Markdown 失败')
    } finally {
      setExportingMd(false)
    }
  }

  const handleProposeSelfHeal = async () => {
    if (!detail || !healCaseId.trim()) {
      toast.error('请先选择失败的浏览器步骤 ID')
      return
    }
    setProposingHeal(true)
    try {
      const prop = await proposeQaSelfHeal(detail.id, { case_id: healCaseId.trim(), old_selector: healOldSel.trim() })
      setHealOldSel(prop.old_selector)
      setHealNewSel(prop.new_selector)
      setHealRationale(`${prop.rationale}（置信度 ${Math.round(prop.confidence * 100)}%，分析 DOM 候选 ${prop.dom_candidates_count} 个）`)
      toast.success(`AI 已基于失败页最新 DOM 推荐定位器：${prop.new_selector}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '自动推断定位器失败')
    } finally {
      setProposingHeal(false)
    }
  }

  const handleRetestFailed = async () => {
    if (!detail) return
    setRetesting(true)
    try {
      const res = await retestQaRun(detail.id)
      setRuns((prev) => [res.run, ...prev])
      setSelectedId(res.run.id)
      setDetail(res.run)
      syncDiagnosis(res.run.diagnosis ?? null, res.run)
      toast.success(
        `失败项复测完成：已修复 ${res.round_diff.fixed_cases.length} 项，仍失败 ${res.round_diff.still_failing.length} 项`,
      )
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '一键复测失败')
    } finally {
      setRetesting(false)
    }
  }

  const handleMarkKnownIssue = async (item: QaRunCase) => {
    if (!detail) return
    setMarkingCaseId(item.case_id)
    try {
      const rule = await markQaKnownIssue(detail.id, {
        case_id: item.case_id,
        reason: item.reasons[0] || `${item.title} 已知环境/业务例外（14 天内自动抑制误报）`,
        ttl_days: 14,
      })
      toast.success(`已沉淀为已知问题噪音规则（#${rule.id}，可在「业务知识库」管理）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '标记已知问题失败')
    } finally {
      setMarkingCaseId(null)
    }
  }

  const handleSelfHeal = async (adopt: boolean) => {
    if (!detail || !healCaseId.trim() || !healNewSel.trim()) {
      toast.error('请填写用例 ID 与新定位器')
      return
    }
    setHealing(true)
    try {
      const res = await applyQaSelfHeal(detail.id, {
        case_id: healCaseId.trim(),
        old_selector: healOldSel.trim(),
        new_selector: healNewSel.trim(),
        verify_run: !adopt,
        adopt,
      })
      setHealResult({
        diff: typeof res.diff === 'string' ? res.diff : JSON.stringify(res.diff, null, 2),
        adopted: res.adopted,
        verification_outcome: res.verification_run?.outcome,
      })
      if (res.adopted) {
        toast.success('定位器自愈补丁已采纳并写入声明式套件库！')
      } else {
        toast.success(`定位器自愈验证完成：${res.verification_run?.outcome ?? '已生成 Diff'}`)
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '定位器自愈失败')
    } finally {
      setHealing(false)
    }
  }

  const handleSubmitDefect = async () => {
    if (!detail || !confirmDefect) return
    setSubmittingDefect(true)
    try {
      const created = await createDefectFromQaRun(detail.id, {
        title: defectTitle.trim(),
        description: defectDesc.trim(),
        severity: defectSeverity,
        reproduction_steps: diagnosis?.defect_draft?.reproduction_steps ?? diagnosis?.reproduction_steps ?? [],
        evidence_refs: diagnosis?.evidence_refs ?? [],
        human_confirmed: true,
      })
      toast.success(`已正式创建缺陷单 ${created.defect_id}`)
      setConfirmDefect(false)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '提交缺陷失败')
    } finally {
      setSubmittingDefect(false)
    }
  }

  const screenshots = (detail?.artifacts ?? []).filter((a) => a.mime_type.startsWith('image/'))

  return (
    <div className="space-y-4">
      <PageHeader
        title="报告与缺陷工作台"
        description="统一查看声明式执行结果、66 菜单/多站矩阵/广告合规巡检明细、截图证据、Gemini 多模态诊断、定位器自愈与 Markdown 验收导出。"
      >
        <Button variant="outline" size="sm" onClick={() => void loadRuns()} disabled={loading}>
          <RefreshCw className={`mr-1.5 size-4 ${loading ? 'animate-spin' : ''}`} />
          刷新
        </Button>
      </PageHeader>

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="reports">执行报告与多模态诊断</TabsTrigger>
          <TabsTrigger value="clients">多端真机对比</TabsTrigger>
          <TabsTrigger value="defects">项目缺陷单列表</TabsTrigger>
        </TabsList>

        <TabsContent value="reports" className="mt-4">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-start">
            {/* Run list sidebar */}
            <Card className="lg:col-span-4 min-w-0 lg:sticky lg:top-4">
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">执行历史（{runs.length}）</CardTitle>
              </CardHeader>
              <CardContent className="space-y-1.5 max-h-[75vh] overflow-y-auto">
                {runs.map((run) => (
                  <button
                    key={run.id}
                    type="button"
                    onClick={() => void selectRun(run.id)}
                    className={`w-full rounded-md border p-2.5 text-left transition-colors ${
                      selectedId === run.id ? 'border-primary bg-muted/70' : 'hover:bg-muted/40'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium">{run.suite_name || run.suite_id}</span>
                      <Badge className={OUTCOME_BADGE[run.outcome] ?? ''}>{run.outcome}</Badge>
                    </div>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {run.pack_slug} · {run.passed_cases}/{run.total_cases} 通过 · 失败 {run.failed_cases}
                    </p>
                  </button>
                ))}
                {!loading && runs.length === 0 && <p className="text-xs text-muted-foreground py-6 text-center">暂无报告记录</p>}
              </CardContent>
            </Card>

            {/* Detail & Diagnosis Panel */}
            <div className="space-y-4 lg:col-span-8 min-w-0">
              {detail ? (
                <>
                  <Card>
                    <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <CardTitle className="text-base">{detail.suite_name || detail.suite_id}</CardTitle>
                          <Badge className={OUTCOME_BADGE[detail.outcome] ?? ''}>{detail.outcome}</Badge>
                          <Badge variant="outline">{detail.risk_level} · {detail.approval_status}</Badge>
                          {typeof detail.summary?.teardown_count === 'number' && (detail.summary.teardown_count as number) > 0 && (
                            <Badge variant="secondary">
                              回滚清理：{detail.summary.teardown_verified ? '已验证' : '需核查'}
                            </Badge>
                          )}
                        </div>
                        <CardDescription className="mt-1 text-xs">
                          Run {detail.id.slice(0, 8)} · 通过 {detail.passed_cases}/{detail.total_cases} · 失败 {detail.failed_cases} · 阻塞 {detail.blocked_cases} · 证据 {detail.artifacts.length} 份
                        </CardDescription>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {(detail.failed_cases > 0 || detail.blocked_cases > 0) && (
                          <Button size="sm" variant="secondary" onClick={() => void handleRetestFailed()} disabled={retesting}>
                            {retesting ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <RefreshCw className="mr-1.5 size-3.5" />}
                            一键复测失败项
                          </Button>
                        )}
                        {detail.mode === 'explore' && (
                          <Button size="sm" variant="secondary" onClick={() => void handleCrystallize()} disabled={crystallizing}>
                            {crystallizing ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Sparkles className="mr-1.5 size-3.5" />}
                            一键沉淀为 YAML 套件
                          </Button>
                        )}
                        <Button size="sm" variant="outline" onClick={() => void handleExportMarkdown()} disabled={exportingMd}>
                          {exportingMd ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Download className="mr-1.5 size-3.5" />}
                          导出 Markdown 验收报告
                        </Button>
                        <Button size="sm" onClick={() => void handleDiagnose()} disabled={diagnosing}>
                          {diagnosing ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <BrainCircuit className="mr-1.5 size-4" />}
                          {diagnosing ? 'AI 诊断中…' : 'AI 多模态故障诊断'}
                        </Button>
                      </div>
                    </CardHeader>
                    <CardContent className="space-y-3">
                      <BusinessChecks run={detail} />
                      {Boolean(detail.summary?.agent_summary || detail.summary?.agent_answer_markdown) && (
                        <div className="rounded-lg border border-primary/30 bg-primary/[0.04] p-3.5 space-y-2 text-xs">
                          <p className="font-semibold text-sm text-primary">AI 业务核验结论</p>
                          {typeof detail.summary?.agent_summary === 'string' && (
                            <p className="text-sm font-medium leading-relaxed break-words">{String(detail.summary.agent_summary)}</p>
                          )}
                          {typeof detail.summary?.agent_answer_markdown === 'string' && (
                            <div className="rounded border bg-background p-3 max-h-96 overflow-auto whitespace-pre-wrap break-words leading-6">
                              {String(detail.summary.agent_answer_markdown)}
                            </div>
                          )}
                        </div>
                      )}

                      {crystallizedYaml && (
                        <div className="rounded-lg border border-primary/40 bg-muted/20 p-3 space-y-1.5">
                          <p className="text-xs font-semibold text-primary">探索路径已成功沉淀并保存至声明式套件库：</p>
                          <pre className="max-h-48 overflow-auto font-mono text-[11px]">{crystallizedYaml}</pre>
                        </div>
                      )}

                      {Boolean(detail.summary?.round_diff && typeof detail.summary.round_diff === 'object') && (() => {
                        const rd = detail.summary.round_diff as {
                          retest_of: string
                          original_outcome: string
                          retest_outcome: string
                          fixed_cases: string[]
                          still_failing: string[]
                        }
                        return (
                          <div className="rounded-lg border border-primary/30 bg-primary/[0.04] p-3 text-xs space-y-1">
                            <p className="font-semibold">
                              首轮 vs 复测对比（原 Run {rd.retest_of.slice(0, 8)}：{rd.original_outcome} → 复测：{rd.retest_outcome}）
                            </p>
                            <p className="text-muted-foreground">
                              已修复通过：<strong className="text-status-success">{rd.fixed_cases.length}</strong>（{rd.fixed_cases.join(', ') || '无'}） ·
                              仍失败：<strong className="text-status-danger">{rd.still_failing.length}</strong>（{rd.still_failing.join(', ') || '无'}）
                            </p>
                          </div>
                        )
                      })()}

                      {detail.cases.map((c) => (
                        <div key={c.case_id} className="rounded-lg border p-3 space-y-2">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              {c.outcome === 'PASS' ? (
                                <CheckCircle2 className="size-4 text-status-success" />
                              ) : (
                                <AlertTriangle className="size-4 text-status-danger" />
                              )}
                              <span className="text-sm font-medium">{c.case_id} · {c.title}</span>
                              <Badge variant="outline" className="text-[10px]">{c.kind}</Badge>
                            </div>
                            <div className="flex items-center gap-2">
                              {c.outcome !== 'PASS' && (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  className="h-6 px-2 text-[11px]"
                                  disabled={markingCaseId === c.case_id}
                                  onClick={() => void handleMarkKnownIssue(c)}
                                >
                                  标为已知问题
                                </Button>
                              )}
                              <span className="text-xs text-muted-foreground">{c.duration_ms} ms</span>
                            </div>
                          </div>
                          {c.reasons.length > 0 && (
                            <ul className="list-disc pl-5 text-xs text-status-danger space-y-0.5">
                              {c.reasons.slice(0, 8).map((r, idx) => (
                                <li key={idx} className="break-all">{r}</li>
                              ))}
                            </ul>
                          )}
                          {c.assertions.length > 0 && (
                            <div className="space-y-1.5 text-xs">
                              {c.assertions.map((a, idx) => {
                                const fmtVal = (val: unknown): { short: string; full: string | null } => {
                                  if (val === undefined) return { short: '—', full: null }
                                  if (val === null || typeof val !== 'object') {
                                    const s = JSON.stringify(val)
                                    return s.length <= 120 ? { short: s, full: null } : { short: `${s.slice(0, 120)}…`, full: s }
                                  }
                                  if (Array.isArray(val)) {
                                    const raw = JSON.stringify(val)
                                    if (raw.length <= 120) return { short: raw, full: null }
                                    return { short: `Array(${val.length} 项)`, full: JSON.stringify(val, null, 2) }
                                  }
                                  const keys = Object.keys(val as Record<string, unknown>)
                                  const raw = JSON.stringify(val)
                                  if (raw.length <= 120) return { short: raw, full: null }
                                  return {
                                    short: `Object(${keys.length} 字段: ${keys.slice(0, 5).join(', ')}${keys.length > 5 ? ', …' : ''})`,
                                    full: JSON.stringify(val, null, 2),
                                  }
                                }
                                const expFmt = fmtVal(a.expected)
                                const actFmt = fmtVal(a.actual)
                                return (
                                  <div key={idx} className="rounded border bg-muted/15 px-2.5 py-1.5 space-y-1">
                                    <div className="flex flex-wrap items-center gap-2 text-muted-foreground">
                                      <Badge variant={a.status === 'PASS' ? 'secondary' : 'outline'} className="text-[10px] shrink-0">
                                        {a.status}
                                      </Badge>
                                      <span className="font-mono text-foreground/90">{a.kind}{a.path ? ` (${a.path})` : ''}</span>
                                      <span className="break-all">预期：{expFmt.short}</span>
                                      <span className="break-all">实际：{actFmt.short}</span>
                                    </div>
                                    {actFmt.full && (
                                      <details>
                                        <summary className="cursor-pointer text-[11px] text-primary hover:underline">
                                          展开实际返回 JSON 详情
                                        </summary>
                                        <pre className="mt-1 max-h-48 overflow-auto rounded bg-background p-2 font-mono text-[11px] whitespace-pre-wrap break-all border">
                                          {actFmt.full.slice(0, 12000)}{actFmt.full.length > 12000 ? '\n... (已截断，完整内容请查看证据文件)' : ''}
                                        </pre>
                                      </details>
                                    )}
                                  </div>
                                )
                              })}
                            </div>
                          )}
                          <PatrolDetailPanel item={c} />
                        </div>
                      ))}

                      {screenshots.length > 0 && (
                        <div className="space-y-2 pt-2">
                          <h3 className="flex items-center gap-1.5 text-sm font-medium">
                            <Eye className="size-4" />
                            页面截图证据（SHA256 已固化）
                          </h3>
                          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                            {screenshots.map((art) => (
                              <a
                                key={art.id}
                                href={qaArtifactUrl(detail.id, art.id)}
                                target="_blank"
                                rel="noreferrer"
                                className="block overflow-hidden rounded-lg border hover:border-primary"
                              >
                                <img
                                  src={qaArtifactUrl(detail.id, art.id)}
                                  alt={art.name}
                                  className="max-h-56 w-full object-cover object-top"
                                />
                                <p className="truncate bg-muted/40 px-2 py-1 text-[11px] text-muted-foreground">
                                  {art.step_id} · {art.name}
                                </p>
                              </a>
                            ))}
                          </div>
                        </div>
                      )}
                    </CardContent>
                  </Card>

                  {/* Multimodal Diagnosis, Locator Self-Heal & One-Click Defect Submission (L2) */}
                  {diagnosis && (
                    <Card className="border-primary/40">
                      <CardHeader>
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <CardTitle className="flex items-center gap-2 text-base">
                            <BrainCircuit className="size-4 text-primary" />
                            资深测试 AI 根因诊断
                          </CardTitle>
                          <div className="flex gap-1.5">
                            <Badge>{diagnosis.root_cause_category}</Badge>
                            <Badge variant="outline">{diagnosis.severity}</Badge>
                            {diagnosis.model_meta?.multimodal_used && (
                              <Badge variant="secondary">视觉读图已启用</Badge>
                            )}
                            {diagnosis.baseline_pass_run_id && (
                              <Badge variant="outline">已对比历史 PASS ({diagnosis.baseline_pass_run_id.slice(0, 8)})</Badge>
                            )}
                          </div>
                        </div>
                        <CardDescription className="text-sm text-foreground">{diagnosis.summary}</CardDescription>
                      </CardHeader>
                      <CardContent className="space-y-4">
                        {diagnosis.visual_findings.length > 0 && (
                          <div className="rounded-md bg-muted/40 p-3 text-xs space-y-1">
                            <p className="font-semibold">视觉截图观察：</p>
                            <ul className="list-disc pl-4 space-y-0.5">
                              {diagnosis.visual_findings.map((f, i) => <li key={i}>{f}</li>)}
                            </ul>
                          </div>
                        )}
                        <div className="text-xs leading-relaxed text-muted-foreground whitespace-pre-wrap">
                          {diagnosis.evidence_analysis}
                        </div>

                        {/* Locator Self-Heal Interactive Panel */}
                        <div className="rounded-lg border bg-muted/15 p-3 space-y-2.5">
                          <div className="flex items-center gap-2 text-xs font-semibold">
                            <Zap className="size-3.5 text-primary" />
                            定位器一键自愈与沙箱重跑验证
                          </div>
                          {diagnosis.locator_self_heal_diff && (
                            <pre className="rounded-md border bg-background p-2 text-[11px] overflow-auto">{diagnosis.locator_self_heal_diff}</pre>
                          )}
                          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                            <div>
                              <Label htmlFor="heal-case-id" className="text-[11px]">步骤 ID</Label>
                              <Input id="heal-case-id" className="mt-1 h-8 text-xs" value={healCaseId} onChange={(e) => setHealCaseId(e.target.value)} />
                            </div>
                            <div>
                              <Label htmlFor="heal-old-sel" className="text-[11px]">原定位器（可留空自动替换）</Label>
                              <Input id="heal-old-sel" className="mt-1 h-8 text-xs" value={healOldSel} onChange={(e) => setHealOldSel(e.target.value)} placeholder=".old-selector" />
                            </div>
                            <div>
                              <Label htmlFor="heal-new-sel" className="text-[11px]">新定位器（推荐语义选择器）</Label>
                              <Input id="heal-new-sel" className="mt-1 h-8 text-xs" value={healNewSel} onChange={(e) => setHealNewSel(e.target.value)} placeholder="[data-testid=...]" />
                            </div>
                          </div>
                          <div className="flex flex-wrap gap-2">
                            <Button size="sm" variant="secondary" disabled={proposingHeal || !healCaseId.trim()} onClick={() => void handleProposeSelfHeal()}>
                              {proposingHeal ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <BrainCircuit className="mr-1.5 size-3.5" />}
                              AI 自动读最新 DOM 推断定位器
                            </Button>
                            <Button size="sm" variant="outline" disabled={healing || !healCaseId.trim()} onClick={() => void handleSelfHeal(false)}>
                              {healing ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : null}
                              生成 Diff 并验证重跑
                            </Button>
                            <Button size="sm" disabled={healing || !healNewSel.trim()} onClick={() => void handleSelfHeal(true)}>
                              采纳并写入套件库
                            </Button>
                          </div>
                          {healRationale && <p className="text-[11px] text-primary">{healRationale}</p>}
                          {healResult && (
                            <div className="space-y-1 text-xs">
                              <p className="text-muted-foreground">
                                {healResult.adopted ? '已采纳并持久化至配置包' : `验证重跑结论：${healResult.verification_outcome ?? '完成'}`}
                              </p>
                              <pre className="rounded border bg-background p-2 font-mono text-[11px] overflow-auto">{healResult.diff}</pre>
                            </div>
                          )}
                        </div>

                        {diagnosis.defect_draft && (
                          <div className="space-y-3 rounded-lg border p-3">
                            <div className="flex items-center gap-2 text-sm font-semibold">
                              <Bug className="size-4 text-status-danger" />
                              一键提缺陷单草稿（L2 需人工确认）
                            </div>
                            <div className="grid grid-cols-1 gap-2 sm:grid-cols-4">
                              <div className="sm:col-span-3">
                                <Label htmlFor="defect-title">缺陷标题</Label>
                                <Input id="defect-title" className="mt-1" value={defectTitle} onChange={(e) => setDefectTitle(e.target.value)} />
                              </div>
                              <div>
                                <Label htmlFor="defect-sev">严重度</Label>
                                <Input id="defect-sev" className="mt-1" value={defectSeverity} onChange={(e) => setDefectSeverity(e.target.value)} />
                              </div>
                            </div>
                            <div>
                              <Label htmlFor="defect-desc">缺陷描述与证据</Label>
                              <textarea
                                id="defect-desc"
                                rows={4}
                                className="mt-1 w-full rounded-md border bg-background p-2 text-xs"
                                value={defectDesc}
                                onChange={(e) => setDefectDesc(e.target.value)}
                              />
                            </div>
                            <label className="flex items-center gap-2 text-xs">
                              <input type="checkbox" checked={confirmDefect} onChange={(e) => setConfirmDefect(e.target.checked)} />
                              <ShieldCheck className="size-3.5 text-primary" />
                              我已核对失败证据与截图，确认将该缺陷正式提交至项目缺陷单系统（L2 人工拍板）。
                            </label>
                            <Button
                              size="sm"
                              disabled={!confirmDefect || !defectTitle.trim() || submittingDefect}
                              onClick={() => void handleSubmitDefect()}
                            >
                              {submittingDefect ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Bug className="mr-1.5 size-3.5" />}
                              确认并正式提 Bug 单
                            </Button>
                          </div>
                        )}
                      </CardContent>
                    </Card>
                  )}
                </>
              ) : (
                <Card>
                  <CardContent className="py-12 text-center text-sm text-muted-foreground">
                    请从左侧选择一次运行记录查看报告与多模态诊断。
                  </CardContent>
                </Card>
              )}
            </div>
          </div>
        </TabsContent>

        <TabsContent value="clients" className="mt-4">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {[
              { key: 'desktop_chromium', label: '桌面浏览器 (Playwright Chromium)' },
              { key: 'android_real_chrome', label: 'Android 真机 (Chrome)' },
              { key: 'ios_real_safari', label: 'iPhone 真机 (Safari)' },
            ].map((col) => {
              const matchedRun = runs.find((r) => {
                const ct = String((r.summary as Record<string, unknown> | undefined)?.client_target || '')
                if (col.key === 'desktop_chromium') {
                  return !ct || ct === 'desktop_chromium' || ct === 'desktop'
                }
                if (col.key === 'android_real_chrome') {
                  return ct === 'android_real_chrome' || ct.startsWith('android:')
                }
                return ct === 'ios_real_safari' || ct.startsWith('ios:')
              })
              const firstShot = matchedRun?.artifacts?.find((a) => a.kind === 'screenshot')
              const firstBrowserCase = matchedRun?.cases?.find((c) => c.detail && (c.detail.client_evidence || c.detail.mobile_checks))
              const mc = firstBrowserCase?.detail?.mobile_checks as Record<string, unknown> | undefined
              const ce = firstBrowserCase?.detail?.client_evidence as Record<string, unknown> | undefined
              return (
                <Card key={col.key} className="min-w-0">
                  <CardHeader className="pb-2">
                    <div className="flex items-center justify-between gap-2">
                      <CardTitle className="text-sm">{col.label}</CardTitle>
                      {matchedRun ? (
                        <Badge variant="outline" className={OUTCOME_BADGE[matchedRun.outcome] || ''}>
                          {matchedRun.outcome}
                        </Badge>
                      ) : (
                        <Badge variant="secondary">暂无记录</Badge>
                      )}
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-2 text-xs">
                    {matchedRun ? (
                      <>
                        <div className="font-medium truncate">{matchedRun.suite_name}</div>
                        <div className="text-muted-foreground">
                          通过 {matchedRun.passed_cases}/{matchedRun.total_cases} · 失败 {matchedRun.failed_cases} · 阻塞 {matchedRun.blocked_cases}
                        </div>
                        {ce && (
                          <div className="text-[11px] text-muted-foreground">
                            设备：{String(ce.device_model || '-')} · {String(ce.os_version || '')} {String(ce.browser_name || '')} {String(ce.browser_version || '')}
                          </div>
                        )}
                        {mc && (
                          <div className="text-[11px] text-muted-foreground">
                            视口 {String(mc.viewport_width ?? '-')}×{String(mc.viewport_height ?? '-')} ·{' '}
                            {mc.horizontal_overflow ? `横向溢出 +${String(mc.overflow_px ?? 0)}px` : '无水平溢出'}
                          </div>
                        )}
                        {firstShot && (
                          <img
                            src={qaArtifactUrl(matchedRun.id, firstShot.id)}
                            alt={col.label}
                            className="w-full max-h-64 object-contain rounded border bg-muted/20"
                          />
                        )}
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="w-full"
                          onClick={() => {
                            setSelectedId(matchedRun.id)
                            setTab('reports')
                          }}
                        >
                          查看完整报告
                        </Button>
                      </>
                    ) : (
                      <p className="text-muted-foreground py-6 text-center">
                        在任务中心勾选此客户端发起一次测试后，此处自动展示并排对比结果。
                      </p>
                    )}
                  </CardContent>
                </Card>
              )
            })}
          </div>
        </TabsContent>

        <TabsContent value="defects" className="mt-4">
          <Suspense fallback={<div className="grid min-h-[200px] place-items-center"><Loader2 className="size-6 animate-spin" /></div>}>
            <LegacyDefectPage />
          </Suspense>
        </TabsContent>
      </Tabs>
    </div>
  )
}
