import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import PageHeader from '@/components/PageHeader'
import { BusinessVerification, isBusinessSuite } from './BusinessVerification'
import { BusinessChecks } from './BusinessChecks'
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
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from '@/ui'
import {
  ArrowRight,
  BrainCircuit,
  Bug,
  CheckCircle2,
  Clock,
  FileCheck,
  Globe,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  ShieldCheck,
  Sparkles,
  Square,
  Wifi,
  Zap,
} from '@/lib/icons'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import MobileDeviceSelector from './MobileDeviceSelector'
import EvalWorkbenchPanel from './EvalWorkbenchPanel'
import { fetchAiResolve, type AiResolveResult } from '@/api/aiConfig'
import {
  cancelQaRun,
  createDefectFromQaRun,
  crystallizeQaAgentRun,
  fetchQaKnowledgeOverview,
  fetchQaPacks,
  fetchQaRuns,
  launchQaAgentTask,
  launchQaExplore,
  launchQaRun,
  nlDispatchQa,
  planQaRequirement,
  preflightQaPack,
  qaArtifactUrl,
  type QaBusinessTargets,
  type QaKnowledgeOverview,
  type QaNlPlan,
  type QaPackSummary,
  type QaPreflightResult,
  type QaReactTraceStep,
  type QaRequirementPlan,
  type QaRunRecord,
  type QaSuiteSummary,
} from '@/api/qaAgent'

const CATEGORY_LABEL: Record<string, string> = {
  smoke: '主链路冒烟',
  patrol: '批量自动巡检',
  i18n: '多站多语矩阵',
  ads: '广告与合规巡检',
  cross_end: '跨端一致性对账',
  generated: 'AI 编译场景',
  regression: '回归套件',
}

const QUICK_PROMPTS = [
  '核验主站和 bball1 的资讯，按球类和上线网站对比 PC 与 H5',
  '帮我检查一下当前正在进行的比赛，是否存在热门联赛或者热门球队的比赛',
  '核对 Test5 首页热门赛事与资讯面板，检查是否有占位文案或视觉异常',
  '检查当前进行中比赛里有没有关联直播主播或赛前预测数据',
  '帮我冒烟测试核心接口和首页，并检查广告合规',
]

function outcomeBadgeVariant(outcome: string): 'default' | 'secondary' | 'destructive' | 'outline' {
  if (outcome === 'PASS') return 'default'
  if (outcome === 'FAIL') return 'destructive'
  if (outcome === 'RUNNING') return 'secondary'
  return 'outline'
}

function actionLabel(action: string): string {
  const map: Record<string, string> = {
    search_api_catalog: '检索接口目录',
    search_knowledge_and_requirements: '检索知识库与需求',
    call_readonly_api: '调用只读接口',
    call_authenticated_api: '带登录态接口调用',
    inspect_cached_data: '钻取响应字段',
    cross_check_datasets: '交叉核对数据集',
    inspect_live_page: '浏览器实时巡检',
    browser_execute_flow: '浏览器交互流',
    run_declarative_suite: '执行声明式套件',
    crystallize_to_suite: '固化为 YAML 回归套件',
    finish: '输出业务结论',
  }
  return map[action] || action
}

const REQ_CATEGORY_LABEL: Record<string, string> = {
  positive: '正向主流程',
  negative: '逆向异常',
  boundary: '边界值',
  permission: '权限安全',
  cross_end_ui: '跨端与页面',
}

export default function TasksPage() {
  useDocumentTitle('任务中心 · 资深测试 AI Agent')
  const livePanelRef = useRef<HTMLDivElement | null>(null)
  const verifyRef = useRef<HTMLDivElement | null>(null)
  const scrollTimer = useRef<number | undefined>(undefined)
  const [activeFlow, setActiveFlow] = useState('')
  const planVersion = useRef(0)

  const [packs, setPacks] = useState<QaPackSummary[]>([])
  const [activeSlug, setActiveSlug] = useState<string>('')
  const [runs, setRuns] = useState<QaRunRecord[]>([])
  const [selectedRunId, setSelectedRunId] = useState<string>('')
  const loadingController = useRef<AbortController | null>(null)
  const [knowledgeOv, setKnowledgeOv] = useState<QaKnowledgeOverview | null>(null)
  const [aiStatus, setAiStatus] = useState<AiResolveResult | null>(null)
  const [preflight, setPreflight] = useState<QaPreflightResult | null>(null)

  const [loading, setLoading] = useState(true)
  const [preflighting, setPreflighting] = useState(false)
  const [runningSuite, setRunningSuite] = useState<string | null>(null)
  const [pendingConfirm, setPendingConfirm] = useState<QaSuiteSummary | null>(null)
  const [asyncMode, setAsyncMode] = useState(true)
  const [clientTargets, setClientTargets] = useState<string[]>(['desktop_chromium'])

  // Conversational Agent & NL Planner state
  const [heroMode, setHeroMode] = useState<'instant' | 'requirement'>('instant')
  const [nlPrompt, setNlPrompt] = useState('')
  const promptLength = Array.from(nlPrompt.trim()).length
  const canSubmit = promptLength >= 2 && promptLength <= 1600
  const [agentBusy, setAgentBusy] = useState(false)
  const [nlBusy, setNlBusy] = useState(false)
  const [nlPlan, setNlPlan] = useState<QaNlPlan | null>(null)
  const changePrompt = (next: string) => {
    planVersion.current += 1
    setNlPlan(null)
    setNlPrompt(next)
  }

  // V4.5 Two-Stage New Requirement Testing state
  const [reqText, setReqText] = useState('')
  const [reqPlanning, setReqPlanning] = useState(false)
  const [reqPlan, setReqPlan] = useState<QaRequirementPlan | null>(null)
  const [reqClarification, setReqClarification] = useState('')

  // Live Conclusion Card Closed-Loop actions (Crystallize / Defect / Rerun)
  const [crystallizing, setCrystallizing] = useState(false)
  const [crystallizedSuiteId, setCrystallizedSuiteId] = useState<string | null>(null)
  const [showDefectForm, setShowDefectForm] = useState(false)
  const [defectTitle, setDefectTitle] = useState('')
  const [defectSeverity, setDefectSeverity] = useState('P1')
  const [defectSubmitting, setDefectSubmitting] = useState(false)

  // Slow-track exploration state
  const [exploreUrl, setExploreUrl] = useState('')
  const [exploreMaxPages, setExploreMaxPages] = useState(5)
  const [exploring, setExploring] = useState(false)

  const loadData = async (preferredRunId?: string) => {
    loadingController.current?.abort()
    const controller = new AbortController()
    loadingController.current = controller
    const { signal } = controller
    setLoading(true)
    try {
      const [packList, runList, aiRes] = await Promise.all([
        fetchQaPacks(signal),
        fetchQaRuns({ limit: 25 }, signal),
        fetchAiResolve(signal).catch(() => null),
      ])
      if (signal.aborted) return
      setPacks(packList)
      setRuns(runList)
      setAiStatus(aiRes)
      const slug = activeSlug || packList[0]?.slug || ''
      if (slug && !activeSlug) {
        setActiveSlug(slug)
        const defPack = packList.find((p) => p.slug === slug) ?? packList[0]
        if (defPack) {
          const testEnv = defPack.environments.test || Object.values(defPack.environments)[0]
          if (testEnv?.web_url) setExploreUrl(testEnv.web_url)
        }
      }
      const nextId = preferredRunId || selectedRunId
      setSelectedRunId(runList.some(r => r.id === nextId) ? nextId : runList[0]?.id || '')
    } catch (err) {
      if (!signal.aborted) toast.error(err instanceof Error ? err.message : '加载任务中心数据失败')
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }

  useEffect(() => {
    void loadData()
    return () => {
      loadingController.current?.abort()
      window.clearTimeout(scrollTimer.current)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!activeSlug) return
    const controller = new AbortController()
    setKnowledgeOv(null)
    void fetchQaKnowledgeOverview(activeSlug, controller.signal).then(overview => {
      if (!controller.signal.aborted) setKnowledgeOv(overview)
    }).catch(() => null)
    return () => controller.abort()
  }, [activeSlug])

  // Runs already contain the full case list. Refresh all in-flight records in one project-scoped read.
  const activeRunningIds = runs.filter(r => r.status === 'RUNNING').map(r => r.id)
  const activeRunIds = activeRunningIds.slice(0, 100).join(',')
  useEffect(() => {
    if (!activeRunIds) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    const refresh = async () => {
      try {
        const updated = await fetchQaRuns({ run_ids: activeRunIds, limit: 100 }, signal)
        if (signal.aborted) return
        const byId = new Map(updated.map(r => [r.id, r]))
        setRuns(prev => prev.map(r => r.status === 'RUNNING' ? byId.get(r.id) ?? r : r))
      } catch {
        // Preserve the latest observation on a transient read failure.
      } finally {
        if (!signal.aborted) timer = window.setTimeout(refresh, 1500)
      }
    }
    timer = window.setTimeout(refresh, 1500)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [activeRunIds])

  const activePack = useMemo(
    () => packs.find((p) => p.slug === activeSlug) ?? packs[0] ?? null,
    [packs, activeSlug],
  )

  const focusRun = (record: QaRunRecord) => {
    setRuns((prev) => [record, ...prev.filter((r) => r.id !== record.id)])
    setSelectedRunId(record.id)
    window.clearTimeout(scrollTimer.current)
    scrollTimer.current = window.setTimeout(() => {
      livePanelRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' })
    }, 80)
  }

  const handlePreflight = async () => {
    if (!activePack) return
    setPreflighting(true)
    try {
      const res = await preflightQaPack(activePack.slug, 'test')
      setPreflight(res)
      if (res.status === 'READY') toast.success(`${activePack.display_name} 环境预检全部就绪（READY）`)
      else if (res.status === 'DEGRADED') toast.warning(`环境预检降级（DEGRADED）：存在 ${res.unblock_actions.length} 项可选优化`)
      else toast.error('环境预检受阻（BLOCKED）：请按提示检查网络或配置')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '环境预检失败')
    } finally {
      setPreflighting(false)
    }
  }

  const handleRunAgentTask = async (overridePrompt?: string) => {
    const prompt = (overridePrompt ?? nlPrompt).trim()
    if (!activePack || !prompt) {
      toast.error('请用一句话描述你要核验的业务问题或测试目标')
      return
    }
    if (Array.from(prompt).length < 2 || Array.from(prompt).length > 1600) {
      toast.error('请将核验目标调整为 2 至 1600 个字符，保留必要的站点、球类和业务对象')
      return
    }
    changePrompt(prompt)
    setAgentBusy(true)
    try {
      const targetsToRun = clientTargets.length > 0 ? clientTargets : ['desktop_chromium']
      const createdRuns: QaRunRecord[] = []
      for (const ct of targetsToRun) {
        const rec = await launchQaAgentTask({
          pack_slug: activePack.slug,
          instruction: prompt,
          environment: 'test',
          async_mode: asyncMode,
          client_target: ct !== 'desktop_chromium' ? ct : undefined,
        })
        createdRuns.push(rec)
      }
      if (!createdRuns.length) return
      setRuns((prev) => {
        const ids = new Set(createdRuns.map((r) => r.id))
        return [...createdRuns, ...prev.filter((r) => !ids.has(r.id))]
      })
      const record = createdRuns[0]
      setSelectedRunId(record.id)
      if (createdRuns.length > 1) {
        toast.success(`已向 ${createdRuns.length} 个客户端发起 AI 自主核验，均已加入下方任务队列`)
      } else if (record.status === 'RUNNING') {
        toast.success('AI 资深测试 Agent 已启动自主核验，下方实时展示每步接口调用与结论')
      } else {
        toast.success(`AI 业务核验完成（${record.outcome}），结论已展示在下方`)
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '启动 AI 自主核验失败')
    } finally {
      setAgentBusy(false)
    }
  }

  const handleNlDispatch = async (execute: boolean, humanConfirmed = false) => {
    if (!activePack || !canSubmit) {
      toast.error('请输入 2 至 1600 个字符的核验目标')
      return
    }
    const version = ++planVersion.current
    setNlBusy(true)
    try {
      const targetsToRun = execute && clientTargets.length > 0 ? clientTargets : [clientTargets[0] || 'desktop_chromium']
      let lastRes: { plan: QaNlPlan; executed: boolean; requires_confirm: boolean; runs: QaRunRecord[] } | null = null
      const allRuns: QaRunRecord[] = []
      for (const ct of targetsToRun) {
        lastRes = await nlDispatchQa({
          pack_slug: activePack.slug,
          instruction: nlPrompt.trim(),
          execute,
          plan_digest: execute ? nlPlan?.plan_digest : undefined,
          human_confirmed: humanConfirmed,
          async_mode: asyncMode,
          client_target: ct !== 'desktop_chromium' ? ct : undefined,
        })
        if (lastRes.runs?.length) allRuns.push(...lastRes.runs)
      }
      if (!lastRes) return
      const res = { ...lastRes, runs: allRuns }
      if (version !== planVersion.current && !execute) return
      if (version === planVersion.current) setNlPlan(res.plan)
      if (res.executed && res.runs.length > 0) {
        setRuns((prev) => {
          const ids = new Set(res.runs.map((r) => r.id))
          return [...res.runs, ...prev.filter((r) => !ids.has(r.id))]
        })
        setSelectedRunId(res.runs[0].id)
        toast.success(`已发起 ${res.runs.length} 项套件任务，已在下方实况面板实时追踪`)
      } else if (res.requires_confirm) {
        toast.warning(`该计划包含 ${res.plan.risk_level} 高风险动作，请确认后执行`)
      } else {
        toast.success(`已生成多套件执行计划（${res.plan.plan_steps.length} 步）`)
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '多套件规划失败')
    } finally {
      setNlBusy(false)
    }
  }

  const executeSuite = async (suite: QaSuiteSummary, humanConfirmed = false, targets?: QaBusinessTargets) => {
    if (!activePack) return
    if (!targets && isBusinessSuite(activePack, suite.suite_id) && suite.risk_level === 'L0') {
      setHeroMode('instant')
      setActiveFlow(suite.suite_id)
      requestAnimationFrame(() => {
        verifyRef.current?.scrollIntoView?.({ block: 'center' })
        verifyRef.current?.querySelector<HTMLInputElement>('input:not([type=checkbox])')?.focus()
      })
      return
    }
    if (suite.risk_level !== 'L0' && !humanConfirmed) {
      setPendingConfirm(suite)
      return
    }
    setRunningSuite(suite.suite_id)
    setPendingConfirm(null)
    try {
      const targetsToRun = clientTargets.length > 0 ? clientTargets : ['desktop_chromium']
      const createdRuns: QaRunRecord[] = []
      for (const ct of targetsToRun) {
        const rec = await launchQaRun({
          pack_slug: activePack.slug,
          suite_id: suite.suite_id,
          environment: suite.environment,
          extra_vars: targets,
          human_confirmed: humanConfirmed,
          template_hash: humanConfirmed ? suite.template_hash : undefined,
          mode: suite.category === 'patrol' || suite.category === 'i18n' || suite.category === 'ads' ? 'patrol' : 'suite',
          async_mode: asyncMode,
          client_target: ct !== 'desktop_chromium' ? ct : undefined,
        })
        createdRuns.push(rec)
      }
      if (!createdRuns.length) return
      setRuns((prev) => {
        const ids = new Set(createdRuns.map((r) => r.id))
        return [...createdRuns, ...prev.filter((r) => !ids.has(r.id))]
      })
      const record = createdRuns[0]
      setSelectedRunId(record.id)
      if (createdRuns.length > 1) {
        toast.success(`${suite.name} 已在 ${createdRuns.length} 个客户端发起执行，均已加入任务队列`)
      } else if (record.status === 'RUNNING') toast.success(`${suite.name} 已启动，实时进度见上方实况面板`)
      else if (record.outcome === 'PASS') toast.success(`${suite.name} 通过（${record.passed_cases}/${record.total_cases}）`)
      else toast.warning(`${suite.name} 完成：${record.outcome}（通过 ${record.passed_cases}/${record.total_cases}）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '启动执行失败')
    } finally {
      setRunningSuite(null)
    }
  }

  const handleCancelRun = async (runId: string) => {
    try {
      const updated = await cancelQaRun(runId)
      setRuns((prev) => prev.map((r) => (r.id === runId ? updated : r)))
      toast.warning('已发送中止指令，任务将安全退出并清理会话')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '取消运行失败')
    }
  }

  const handlePlanRequirement = async () => {
    if (!activePack || !reqText.trim()) {
      toast.error('请先粘贴或输入新需求描述')
      return
    }
    setReqPlanning(true)
    try {
      const plan = await planQaRequirement({
        pack_slug: activePack.slug,
        requirement_text: reqText.trim(),
      })
      setReqPlan(plan)
      setReqClarification('')
      toast.success(`已拆解 ${plan.test_points.length} 条结构化测试点，请勾选确认后启动执行`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '新需求测试点拆解失败')
    } finally {
      setReqPlanning(false)
    }
  }

  const toggleReqPoint = (pointId: string) => {
    setReqPlan((prev) =>
      prev
        ? {
            ...prev,
            test_points: prev.test_points.map((p) => (p.id === pointId ? { ...p, selected: !p.selected } : p)),
          }
        : prev,
    )
  }

  const handleExecuteRequirementPlan = async () => {
    if (!reqPlan) return
    const checked = reqPlan.test_points.filter((p) => p.selected)
    if (checked.length === 0) {
      toast.error('请至少勾选一条测试点')
      return
    }
    const lines = [
      `【新需求确认执行】${reqPlan.requirement_summary}`,
      ...checked.map(
        (p) =>
          `- [${p.id}][${REQ_CATEGORY_LABEL[p.category] || p.category}][${p.method}] ${p.title}（目标：${p.target_hint}；预期：${p.expected}）`,
      ),
    ]
    if (reqClarification.trim()) {
      lines.push(`【人工补充业务口径】${reqClarification.trim()}`)
    }
    lines.push('请逐条执行上述已确认的测试点（优先实调接口/浏览器交互核验），并在最终结论中逐条输出 PASS/FAIL 及数据证据。')
    const built = lines.join('\n').slice(0, 1550)
    await handleRunAgentTask(built)
  }

  const handleCrystallizeRun = async (runId: string) => {
    setCrystallizing(true)
    setCrystallizedSuiteId(null)
    try {
      const res = await crystallizeQaAgentRun(runId, { promote_to_pack: true })
      setCrystallizedSuiteId(res.suite_id)
      toast.success(`已固化为回归套件「${res.name}」（${res.step_count} 步），已沉淀至测试资产库`)
      void loadData(runId)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '固化回归套件失败（需至少包含 1 步成功的接口或页面调用）')
    } finally {
      setCrystallizing(false)
    }
  }

  const handleSubmitQuickDefect = async () => {
    if (!currentRun) return
    const title = defectTitle.trim() || `[AI 核验缺陷] ${currentRun.suite_name}`
    setDefectSubmitting(true)
    try {
      const created = await createDefectFromQaRun(currentRun.id, {
        title,
        description: agentAnswerMd || agentSummary || `由任务 ${currentRun.id} 一键转缺陷`,
        severity: defectSeverity,
        human_confirmed: true,
      })
      toast.success(`已创建缺陷 ${created.defect_id}：${created.title}`)
      setShowDefectForm(false)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '一键转缺陷失败')
    } finally {
      setDefectSubmitting(false)
    }
  }

  const visibleSuites = useMemo(
    () => (activePack?.suites || []).filter((s) => !s.tags.includes('local-mock-only')),
    [activePack],
  )

  const handleExplore = async () => {
    if (!activePack) return
    setExploring(true)
    try {
      const record = await launchQaExplore({
        pack_slug: activePack.slug,
        start_url: exploreUrl.trim() || undefined,
        environment: 'test',
        max_pages: exploreMaxPages,
      })
      focusRun(record)
      toast.success(`AI 自主页面探索完成：共探索 ${record.total_cases} 页，结论 ${record.outcome}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'AI 自主探索失败')
    } finally {
      setExploring(false)
    }
  }

  // Derive live trace & business answer for currently selected run
  const currentRun = runs.find((r) => r.id === selectedRunId) || runs[0] || null
  const currentTrace: QaReactTraceStep[] = useMemo(() => {
    if (!currentRun) return []
    const fromProg = currentRun.progress?.react_trace
    const fromSum = (currentRun.summary?.react_trace as QaReactTraceStep[] | undefined) || []
    return (fromSum.length >= (fromProg?.length || 0) ? fromSum : fromProg) || []
  }, [currentRun])

  const agentSummary = String(currentRun?.summary?.agent_summary || '')
  const agentAnswerMd = String(currentRun?.summary?.agent_answer_markdown || '')
  const agentFindings = (currentRun?.summary?.findings as Array<{ severity?: string; title?: string; detail?: string }> | undefined) || []
  const learnedFacts = (currentRun?.summary?.learned_facts_saved as string[] | undefined) || []
  const liveShotId =
    currentRun?.progress?.latest_screenshot_artifact_id ||
    (currentRun?.summary?.latest_screenshot_artifact_id as string | undefined) ||
    currentRun?.artifacts?.find((a) => a.mime_type?.startsWith('image/'))?.id ||
    null

  return (
    <div className="space-y-5 pb-8">
      <PageHeader
        title="任务中心 · 资深测试 AI Agent"
        description="用自然语言下发任意业务核验或专项巡检，AI 自主检索项目接口目录、调真实接口交叉核对、看页面截图并直接输出结论。"
      >
        <Button variant="outline" size="sm" onClick={() => void handlePreflight()} disabled={preflighting || !activePack}>
          {preflighting ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <Wifi className="mr-1.5 size-4" />}
          环境预检
        </Button>
        <Link to="/assets?tab=compile">
          <Button variant="secondary" size="sm">
            <Sparkles className="mr-1.5 size-4" />
            AI 编译用例
          </Button>
        </Link>
        <Button variant="outline" size="sm" onClick={() => void loadData(selectedRunId)} disabled={loading}>
          <RefreshCw className={`mr-1.5 size-4 ${loading ? 'animate-spin' : ''}`} />
          刷新
        </Button>
      </PageHeader>

      <MobileDeviceSelector
        values={clientTargets}
        onChange={setClientTargets}
        testUrl={activePack?.environments?.test?.web_url}
      />

      <EvalWorkbenchPanel
        packSlug={activePack?.slug || 'demo-webapp'}
        selectedClients={clientTargets}
      />

      {/* Compact Top Context Strip */}
      <Card>
        <CardContent className="flex flex-wrap items-center justify-between gap-3 py-3">
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-muted-foreground">项目包</span>
              <Select
                value={activePack?.slug ?? ''}
                onValueChange={(v) => {
                  setActiveSlug(v)
                  changePrompt('')
                  setActiveFlow('')
                  setPendingConfirm(null)
                  setPreflight(null)
                  const next = packs.find((p) => p.slug === v)
                  const te = next?.environments.test || (next ? Object.values(next.environments)[0] : undefined)
                  if (te?.web_url) setExploreUrl(te.web_url)
                }}
              >
                <SelectTrigger className="h-8 w-[240px] text-xs" aria-label="选择项目包">
                  <SelectValue placeholder="选择项目配置包" />
                </SelectTrigger>
                <SelectContent>
                  {packs.map((p) => (
                    <SelectItem key={p.slug} value={p.slug}>
                      {p.display_name}（{p.suite_count} 套件）
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {knowledgeOv && (
              <Link to="/knowledge">
                <Badge variant="outline" className="gap-1.5 py-1 text-xs font-normal hover:bg-muted">
                  <BrainCircuit className="size-3.5 text-primary" />
                  已学 {knowledgeOv.api_catalog_total} 接口 · {knowledgeOv.knowledge_files.length} 领域文档 · {knowledgeOv.business_rule_count} Oracle
                </Badge>
              </Link>
            )}

            <Badge variant={aiStatus?.configured ? 'secondary' : 'outline'} className="gap-1.5 py-1 text-xs font-normal">
              <Sparkles className="size-3.5 text-primary" />
              {aiStatus?.configured ? `AI 模型：${aiStatus.provider?.model || aiStatus.provider?.name || '已就绪'}` : '未配置 AI 模型'}
            </Badge>

            <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground select-none">
              <input
                type="checkbox"
                checked={asyncMode}
                onChange={(e) => setAsyncMode(e.target.checked)}
                className="rounded border"
              />
              实时流式执行
            </label>
          </div>

          <Link to="/project-setup" className="text-xs font-medium text-primary hover:underline">
            项目配置 / 账号池 / 钉钉告警 →
          </Link>
        </CardContent>
      </Card>

      {/* Preflight Result Banner */}
      {preflight && (
        <Card className={preflight.status === 'READY' ? 'border-primary/40' : 'border-destructive/40'}>
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <ShieldCheck className="size-4 text-primary" />
                环境预检：{preflight.status}
              </CardTitle>
              <Button size="sm" variant="ghost" onClick={() => setPreflight(null)}>关闭</Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
              {preflight.checks.map((c) => (
                <div key={c.name} className="rounded-md border p-2.5 space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium break-all">{c.name}</span>
                    <Badge variant={c.ok ? 'default' : c.severity === 'WARN' ? 'secondary' : 'destructive'}>
                      {c.ok ? 'OK' : c.severity}
                    </Badge>
                  </div>
                  <p className="text-muted-foreground leading-relaxed break-words">{c.detail}</p>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {/* L1/L2 Explicit Human Confirmation Banner */}
      {pendingConfirm && (
        <Card className="border-destructive/40 bg-muted/30">
          <CardContent className="flex flex-wrap items-center justify-between gap-3 py-4">
            <div className="space-y-1">
              <p className="text-sm font-semibold leading-snug">
                {pendingConfirm.risk_level} {pendingConfirm.risk_level === 'L1' ? '受控写操作' : '高风险任务'}确认 · {pendingConfirm.name}
              </p>
              <p className="text-xs text-muted-foreground leading-relaxed">
                {pendingConfirm.environment} · {pendingConfirm.step_count} 步 · {pendingConfirm.description}
              </p>
              <p className="text-xs text-muted-foreground leading-relaxed">
                {pendingConfirm.risk_level === 'L1'
                  ? '执行前核实账号与初始状态，结束后回读验证恢复结果。'
                  : '仅确认本轮执行，生产环境禁止写入。'}
                {pendingConfirm.template_hash && ` 模板 ${pendingConfirm.template_hash.slice(0, 12)}`}
              </p>
            </div>
            <div className="flex gap-2">
              <Button size="sm" onClick={() => void executeSuite(pendingConfirm, true)}>确认并立即执行</Button>
              <Button size="sm" variant="outline" onClick={() => setPendingConfirm(null)}>取消</Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* HERO ZONE 1: Conversational AI Task Input & V4.5 Two-Stage New Requirement Testing */}
      {activePack && (
        <Card className="border-primary/40 shadow-xs">
          <CardHeader className="pb-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="flex items-center gap-2 text-base leading-snug">
                <Sparkles className="size-4 shrink-0 text-primary" />
                向资深测试 AI Agent 下发任务
              </CardTitle>
              <div className="inline-flex rounded-md border bg-muted/40 p-0.5 text-xs">
                <button
                  type="button"
                  onClick={() => setHeroMode('instant')}
                  className={`rounded px-2.5 py-1 font-medium transition-colors ${
                    heroMode === 'instant' ? 'bg-background text-foreground shadow-xs' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  即时核验 / 自由提问
                </button>
                <button
                  type="button"
                  onClick={() => setHeroMode('requirement')}
                  className={`rounded px-2.5 py-1 font-medium transition-colors ${
                    heroMode === 'requirement' ? 'bg-background text-foreground shadow-xs' : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  新需求两段式测试（拆点→确认→执行）
                </button>
              </div>
            </div>
            <CardDescription className="text-xs leading-relaxed">
              {heroMode === 'instant'
                ? `输入任意业务核验问题（AI 自动检索 ${knowledgeOv?.api_catalog_total ?? 0} 个接口目录与知识库 → 实调接口或浏览器交互核对 → 直接输出带数据的业务结论），也可切换多套件组合规划。`
                : '粘贴新需求说明或上线变更点 → AI 先拆解正向/逆向/边界/跨端测试点矩阵与业务歧义 → 勾选确认后由 ReAct Agent 逐条实测并支持一键固化为回归用例。'}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {heroMode === 'instant' ? (
              <>
                <div className="flex flex-col gap-2 sm:flex-row">
                  <Input
                    aria-label="业务核验目标"
                    aria-invalid={promptLength > 1600}
                    className="flex-1 text-sm"
                    value={nlPrompt}
                    onChange={(e) => changePrompt(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.nativeEvent.isComposing && !agentBusy && !nlBusy) void handleRunAgentTask()
                    }}
                    placeholder="例如：帮我检查一下当前正在进行的比赛，是否存在热门联赛或者热门球队的比赛"
                  />
                  <div className="flex shrink-0 gap-2">
                    <Button
                      size="sm"
                      disabled={agentBusy || nlBusy || !canSubmit}
                      onClick={() => void handleRunAgentTask()}
                    >
                      {agentBusy ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <Zap className="mr-1.5 size-4" />}
                      AI 自主核验并给结论
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={agentBusy || nlBusy || !canSubmit}
                      onClick={() => void handleNlDispatch(false)}
                    >
                      {nlBusy ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <BrainCircuit className="mr-1.5 size-4" />}
                      多套件规划
                    </Button>
                  </div>
                </div>

                {/* Quick Prompt Chips */}
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-muted-foreground mr-1">试试提问：</span>
                  {QUICK_PROMPTS.map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => changePrompt(q)}
                      className="rounded-full border bg-muted/40 px-2.5 py-1 text-[11px] text-foreground/85 hover:bg-primary/10 hover:border-primary/40 transition-colors text-left"
                    >
                      {q}
                    </button>
                  ))}
                </div>

                {promptLength > 1600 && (
                  <p className="text-xs text-destructive" role="alert">核验目标超过 1600 个字符，请精简后再提交。</p>
                )}
                <div ref={verifyRef}>
                  <BusinessVerification pack={activePack} active={activeFlow} onSelect={setActiveFlow}
                    onRun={(suite, targets) => void executeSuite(suite, false, targets)}
                    busy={runningSuite !== null || nlBusy || agentBusy} />
                </div>

                {nlPlan && (
                  <div className="rounded-lg border bg-muted/20 p-3.5 space-y-2.5 text-xs">
                    <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                      <p className="font-semibold text-sm leading-relaxed break-words">{nlPlan.summary}</p>
                      <div className="flex shrink-0 flex-wrap gap-1.5">
                        <Badge variant="outline">{nlPlan.intent}</Badge>
                        <Badge variant={nlPlan.risk_level === 'L0' ? 'secondary' : 'outline'}>{nlPlan.risk_level}</Badge>
                        {nlPlan.ai_used && <Badge variant="secondary">{nlPlan.model || 'AI 规划'}</Badge>}
                      </div>
                    </div>
                    <ol className="list-decimal pl-5 space-y-1 text-muted-foreground leading-relaxed">
                      {nlPlan.plan_steps.map((st, idx) => (
                        <li key={idx} className="break-words">{st}</li>
                      ))}
                    </ol>
                    {nlPlan.recommended_client_target && nlPlan.recommended_client_target !== 'desktop_chromium' && (
                      <div className="flex flex-wrap items-center gap-2 rounded bg-primary/5 border border-primary/20 px-2.5 py-1.5 text-xs">
                        <span>根据指令推荐客户端：<strong>{nlPlan.recommended_client_target === 'android_real_chrome' ? 'Android 真机 Chrome' : 'iPhone 真机 Safari'}</strong></span>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-6 px-2 text-[11px]"
                          onClick={() => {
                            const rec = nlPlan.recommended_client_target!
                            setClientTargets((prev) => (prev.includes(rec) ? prev : [...prev, rec]))
                            toast.success('已将推荐移动真机加入执行矩阵')
                          }}
                        >
                          加入执行客户端
                        </Button>
                      </div>
                    )}
                    {nlPlan.knowledge_hints && nlPlan.knowledge_hints.length > 0 && (
                      <div className="rounded border bg-muted/20 p-2 space-y-1 text-[11px]">
                        <div className="font-semibold text-foreground">知识库命中参考（{nlPlan.knowledge_hints.length}）</div>
                        {nlPlan.knowledge_hints.map((h, i) => (
                          <div key={i} className="text-muted-foreground">
                            <span className="font-medium text-foreground">[{h.source}] {h.title}</span>：{h.snippet}
                          </div>
                        ))}
                      </div>
                    )}
                    <div className="flex flex-wrap gap-2 pt-1">
                      <Button size="sm" disabled={nlBusy || agentBusy || (!nlPlan.selected_suite_ids.length && !nlPlan.explore_url)}
                        onClick={() => void handleNlDispatch(true, nlPlan.requires_confirm)}>
                        {nlPlan.requires_confirm ? `确认 ${nlPlan.risk_level} 并执行套件` : '按此计划执行套件'}
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setNlPlan(null)}>收起计划</Button>
                    </div>
                  </div>
                )}
              </>
            ) : (
              <div className="space-y-3">
                <textarea
                  aria-label="新需求或变更描述"
                  rows={3}
                  value={reqText}
                  onChange={(e) => setReqText(e.target.value)}
                  placeholder="粘贴新需求或变更描述，例如：本次新增篮球首页赛事频道（/basketball）与篮球录像回放（/match-replay/basketball），要求首页接口返回进行中/热门分组、非正常日期参数容错、页面无 404/Console 报错..."
                  className="w-full rounded-md border bg-background px-3 py-2 text-sm leading-relaxed focus:outline-none focus:ring-2 focus:ring-primary/40"
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      setReqText(
                        '验证篮球首页独立微服务（/basketball-service/ee/sports_live/home_match）与用户端篮球频道（/basketball）、推荐频道（/tips）的数据完整性、非法参数容错及页面无报错展示。',
                      )
                    }
                    className="rounded-full border bg-muted/40 px-2.5 py-1 text-[11px] text-foreground/85 hover:bg-primary/10 hover:border-primary/40"
                  >
                    填入示例新需求：篮球频道与推荐页上线验收
                  </button>
                  <Button size="sm" disabled={reqPlanning || !reqText.trim()} onClick={() => void handlePlanRequirement()}>
                    {reqPlanning ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <FileCheck className="mr-1.5 size-4" />}
                    AI 拆解测试点矩阵
                  </Button>
                </div>

                {reqPlan && (
                  <div className="rounded-lg border bg-muted/15 p-3.5 space-y-3 text-xs">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="space-y-0.5">
                        <p className="font-semibold text-sm">{reqPlan.requirement_summary}</p>
                        <p className="text-muted-foreground">
                          已勾选 {reqPlan.test_points.filter((p) => p.selected).length}/{reqPlan.test_points.length} 条测试点
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Badge variant="outline">{reqPlan.risk_level}</Badge>
                        {reqPlan.model && <Badge variant="secondary">{reqPlan.model}</Badge>}
                      </div>
                    </div>

                    <div className="space-y-1.5 max-h-[280px] overflow-y-auto pr-1">
                      {reqPlan.test_points.map((pt) => (
                        <label
                          key={pt.id}
                          className={`flex cursor-pointer items-start gap-2.5 rounded-md border p-2.5 transition-colors ${
                            pt.selected ? 'border-primary/40 bg-background' : 'bg-muted/30 opacity-65'
                          }`}
                        >
                          <input
                            type="checkbox"
                            checked={pt.selected}
                            onChange={() => toggleReqPoint(pt.id)}
                            className="mt-0.5 rounded border"
                          />
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Badge variant="outline" className="font-mono text-[10px]">{pt.id}</Badge>
                              <Badge variant="secondary" className="text-[10px]">{REQ_CATEGORY_LABEL[pt.category] || pt.category}</Badge>
                              <Badge variant="outline" className="text-[10px]">{pt.method}</Badge>
                              {pt.requires_auth && <Badge variant="destructive" className="text-[10px]">需登录态</Badge>}
                              <span className="font-medium text-foreground break-words">{pt.title}</span>
                            </div>
                            <p className="text-muted-foreground break-words">
                              目标：<code className="rounded bg-muted px-1 py-0.5 text-[11px]">{pt.target_hint}</code> · 预期：{pt.expected}
                            </p>
                          </div>
                        </label>
                      ))}
                    </div>

                    {reqPlan.ambiguities.length > 0 && (
                      <div className="rounded-md border border-primary/30 bg-muted/30 p-2.5 space-y-1.5">
                        <p className="font-semibold text-foreground">AI 发现待澄清口径（可选补充）：</p>
                        <ul className="list-disc pl-4 space-y-0.5 text-muted-foreground">
                          {reqPlan.ambiguities.map((a, idx) => (
                            <li key={idx}>{a}</li>
                          ))}
                        </ul>
                        <Input
                          className="h-8 text-xs bg-background"
                          value={reqClarification}
                          onChange={(e) => setReqClarification(e.target.value)}
                          placeholder="可选：在此补充明确口径，执行时将一并喂给 AI Agent..."
                        />
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <Button size="sm" disabled={agentBusy} onClick={() => void handleExecuteRequirementPlan()}>
                        {agentBusy ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <Zap className="mr-1.5 size-4" />}
                        确认测试点并由 AI 逐条执行
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setReqPlan(null)}>清空矩阵</Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* HERO ZONE 2: Live Task Execution Stream & Direct AI Conclusion (ALWAYS ABOVE THE FOLD!) */}
      <div ref={livePanelRef} className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-start">
        {/* Left: Selectable Recent Tasks Queue */}
        <Card className="lg:col-span-4 min-w-0 lg:sticky lg:top-4">
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <Clock className="size-4 text-primary" />
                任务队列与实况（{runs.length}）
              </CardTitle>
              {activeRunningIds.length > 0 && (
                <Badge variant="secondary" className="gap-1 text-[11px]">
                  <Loader2 className="size-3 animate-spin" />
                  {activeRunningIds.length} 运行中
                </Badge>
              )}
            </div>
            <CardDescription className="text-xs">点击任意任务立即查看执行步骤、真实数据证据与结论</CardDescription>
          </CardHeader>
          <CardContent className="space-y-1.5 max-h-[520px] overflow-y-auto pr-1">
            {runs.length === 0 ? (
              <p className="py-6 text-center text-xs text-muted-foreground">暂无任务，请在上方输入一句话发起核验。</p>
            ) : (
              runs.slice(0, 12).map((r) => {
                const isSelected = currentRun?.id === r.id
                const isRunning = r.status === 'RUNNING'
                return (
                  <button
                    key={r.id}
                    type="button"
                    onClick={() => setSelectedRunId(r.id)}
                    className={`w-full rounded-md border p-2.5 text-left transition-colors space-y-1.5 ${
                      isSelected
                        ? 'border-primary bg-primary/[0.06]'
                        : 'hover:bg-muted/40'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="text-xs font-medium leading-snug break-words line-clamp-2">
                        {r.suite_name}
                      </span>
                      <Badge variant={outcomeBadgeVariant(r.outcome)} className="shrink-0 text-[10px]">
                        {isRunning ? '执行中' : r.outcome}
                      </Badge>
                    </div>
                    <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                      <span>{r.mode === 'react_agent' ? 'AI 自主核验' : r.suite_id}</span>
                      <span>
                        {isRunning
                          ? `${r.progress?.percent ?? 10}%`
                          : `${r.passed_cases}/${r.total_cases} 步`}
                      </span>
                    </div>
                  </button>
                )
              })
            )}
          </CardContent>
        </Card>

        {/* Right: Main Live Process + Direct AI Business Answer Panel */}
        <Card className="lg:col-span-8">
          {!currentRun ? (
            <CardContent className="flex min-h-[320px] flex-col items-center justify-center gap-2 text-center text-muted-foreground">
              <BrainCircuit className="size-8 opacity-40" />
              <p className="text-sm font-medium">选择左侧任务或在上方发起新任务</p>
              <p className="text-xs">AI 的每一步思考、真实接口调用、浏览器截图与最终业务结论都将在此实时呈现。</p>
            </CardContent>
          ) : (
            <>
              <CardHeader className="pb-3 border-b">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                  <div className="space-y-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={outcomeBadgeVariant(currentRun.outcome)}>
                        {currentRun.status === 'RUNNING' ? '执行中 RUNNING' : currentRun.outcome}
                      </Badge>
                      <Badge variant="outline" className="text-[11px]">
                        {currentRun.mode === 'react_agent' ? 'ReAct 自主核验' : currentRun.suite_id}
                      </Badge>
                      {typeof currentRun.summary?.model === 'string' && currentRun.summary.model && (
                        <Badge variant="secondary" className="text-[11px]">{String(currentRun.summary.model)}</Badge>
                      )}
                    </div>
                    <CardTitle className="text-base leading-snug break-words">{currentRun.suite_name}</CardTitle>
                  </div>
                  <div className="flex shrink-0 flex-wrap gap-2">
                    {currentRun.status === 'RUNNING' && (
                      <Button size="sm" variant="destructive" onClick={() => void handleCancelRun(currentRun.id)}>
                        <Square className="mr-1 size-3" /> 中止
                      </Button>
                    )}
                    <Link to={`/reports?run=${currentRun.id}`}>
                      <Button size="sm" variant="outline">
                        完整证据报告 <ArrowRight className="ml-1 size-3.5" />
                      </Button>
                    </Link>
                  </div>
                </div>

                {/* Live Progress Bar */}
                {currentRun.status === 'RUNNING' && (
                  <div className="mt-3 space-y-1.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="flex items-center gap-1.5 text-primary font-medium">
                        <Loader2 className="size-3.5 animate-spin" />
                        {currentRun.progress?.current_step || '正在执行中...'}
                      </span>
                      <span className="font-mono text-muted-foreground">{currentRun.progress?.percent ?? 10}%</span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                      <div
                        className="h-full bg-primary transition-[width] duration-300"
                        style={{ width: `${Math.max(6, Math.min(100, currentRun.progress?.percent ?? 12))}%` }}
                      />
                    </div>
                  </div>
                )}
              </CardHeader>

              <CardContent className="space-y-4 pt-4">
                <BusinessChecks run={currentRun} />
                {/* 1. Direct AI Business Answer (Highlight Box) */}
                {(agentSummary || agentAnswerMd) && (
                  <div className="rounded-lg border border-primary/30 bg-primary/[0.04] p-4 space-y-3">
                    <div className="flex items-center gap-2 text-sm font-semibold text-primary">
                      <CheckCircle2 className="size-4 shrink-0" />
                      AI 核验结论
                    </div>
                    {agentSummary && (
                      <p className="text-sm font-semibold leading-relaxed text-foreground break-words">
                        {agentSummary}
                      </p>
                    )}
                    {agentAnswerMd && (
                      <div className="rounded-md border bg-background p-3.5 text-xs sm:text-[13px] leading-7 whitespace-pre-wrap break-words font-sans text-foreground/90 max-h-[420px] overflow-y-auto">
                        {agentAnswerMd}
                      </div>
                    )}
                    {agentFindings.length > 0 && (
                      <div className="space-y-1.5">
                        <p className="text-xs font-semibold">关键发现（{agentFindings.length}）</p>
                        {agentFindings.map((f, i) => (
                          <div key={i} className="rounded-md border bg-background p-2.5 text-xs space-y-1">
                            <div className="flex items-center gap-2">
                              <Badge variant={f.severity === 'P1' ? 'destructive' : 'secondary'}>{f.severity || 'INFO'}</Badge>
                              <span className="font-medium break-words">{f.title}</span>
                            </div>
                            {f.detail && <p className="text-muted-foreground leading-relaxed break-words">{f.detail}</p>}
                          </div>
                        ))}
                      </div>
                    )}
                    {learnedFacts.length > 0 && (
                      <div className="rounded-md border border-primary/30 bg-muted/25 p-2.5 space-y-1 text-xs">
                        <p className="font-semibold text-primary">
                          本次自动沉淀的业务记忆（已写入项目知识库）
                        </p>
                        <ul className="list-disc pl-4 space-y-0.5 text-muted-foreground leading-relaxed">
                          {learnedFacts.map((fact, i) => <li key={i}>{fact}</li>)}
                        </ul>
                      </div>
                    )}

                    {/* V4.5 Direct Closed-Loop Action Bar: Crystallize / Defect / Rerun */}
                    {currentRun.status !== 'RUNNING' && (
                      <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-primary/15">
                        {currentRun.mode === 'react_agent' && (
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={crystallizing}
                            onClick={() => void handleCrystallizeRun(currentRun.id)}
                          >
                            {crystallizing ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Save className="mr-1.5 size-3.5" />}
                            一键固化为回归用例
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setDefectTitle(`[AI 核验缺陷] ${currentRun.suite_name}`)
                            setShowDefectForm((v) => !v)
                          }}
                        >
                          <Bug className="mr-1.5 size-3.5" />
                          一键转缺陷
                        </Button>
                        {currentRun.mode === 'react_agent' && typeof currentRun.summary?.instruction === 'string' && (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={agentBusy}
                            onClick={() => void handleRunAgentTask(String(currentRun.summary?.instruction || ''))}
                          >
                            <RotateCcw className="mr-1.5 size-3.5" />
                            重新执行
                          </Button>
                        )}
                        {crystallizedSuiteId && (
                          <Link to="/assets" className="text-xs font-medium text-primary hover:underline ml-auto">
                            已入库 {crystallizedSuiteId} · 去资产库查看 →
                          </Link>
                        )}
                      </div>
                    )}

                    {showDefectForm && (
                      <div className="rounded-md border bg-background p-3 space-y-2 text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                          <Input
                            className="flex-1 h-8 text-xs"
                            value={defectTitle}
                            onChange={(e) => setDefectTitle(e.target.value)}
                            placeholder="缺陷标题"
                          />
                          <Select value={defectSeverity} onValueChange={setDefectSeverity}>
                            <SelectTrigger className="h-8 w-24 text-xs">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="P0">P0</SelectItem>
                              <SelectItem value="P1">P1</SelectItem>
                              <SelectItem value="P2">P2</SelectItem>
                              <SelectItem value="P3">P3</SelectItem>
                            </SelectContent>
                          </Select>
                          <Button size="sm" disabled={defectSubmitting} onClick={() => void handleSubmitQuickDefect()}>
                            {defectSubmitting ? <Loader2 className="mr-1 size-3.5 animate-spin" /> : null}
                            确认提交缺陷
                          </Button>
                          <Button size="sm" variant="ghost" onClick={() => setShowDefectForm(false)}>取消</Button>
                        </div>
                      </div>
                    )}
                  </div>
                )}

                {/* 2. Live Screenshot Preview (if browser step captured a PNG) */}
                {liveShotId && (
                  <div className="space-y-1.5">
                    <p className="text-xs font-semibold text-muted-foreground">实网浏览器截图证据</p>
                    <img
                      src={qaArtifactUrl(currentRun.id, liveShotId)}
                      alt="实网截图证据"
                      className="max-h-64 w-full rounded-md border object-contain bg-muted/20"
                    />
                  </div>
                )}

                {/* 3. Live ReAct Tool-Call Process Timeline */}
                {currentTrace.length > 0 && (
                  <div className="space-y-2">
                    <p className="text-xs font-semibold text-muted-foreground">
                      AI 自主核验执行过程（共 {currentTrace.length} 步工具调用）
                    </p>
                    <div className="space-y-2">
                      {currentTrace.map((t) => (
                        <div key={t.turn} className="rounded-md border p-3 text-xs space-y-1.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Badge variant="outline" className="font-mono text-[10px]">Step {t.turn}</Badge>
                              <Badge variant="secondary" className="text-[11px]">{actionLabel(t.action)}</Badge>
                              {typeof t.args?.path === 'string' && (
                                <code className="rounded bg-muted px-1.5 py-0.5 text-[11px] break-all">{String(t.args.path)}</code>
                              )}
                              {typeof t.args?.label === 'string' && (
                                <span className="font-medium text-primary">{String(t.args.label)}</span>
                              )}
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                              {t.duration_ms !== undefined && (
                                <span className="font-mono text-[11px] text-muted-foreground">{t.duration_ms}ms</span>
                              )}
                              <Badge variant={outcomeBadgeVariant(t.status)} className="text-[10px]">{t.status}</Badge>
                            </div>
                          </div>
                          {t.thought && (
                            <p className="text-muted-foreground leading-relaxed break-words">{t.thought}</p>
                          )}
                          {t.observation_summary && (
                            <details className="pt-0.5">
                              <summary className="cursor-pointer text-[11px] text-primary hover:underline">
                                查看本步返回数据摘要
                              </summary>
                              <pre className="mt-1.5 max-h-40 overflow-auto rounded bg-muted/40 p-2 font-mono text-[11px] whitespace-pre-wrap break-all">
                                {t.observation_summary}
                              </pre>
                            </details>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* 4. Declarative Suite / Patrol / Explore Step Breakdown (when not ReAct or alongside it) */}
                {currentTrace.length === 0 && !currentRun.summary?.goal_suites && (currentRun.cases?.length ?? 0) > 0 && (
                  <div className="space-y-2">
                    <p className="text-xs font-semibold text-muted-foreground">
                      执行步骤明细（通过 {currentRun.passed_cases}/{currentRun.total_cases}）
                    </p>
                    <div className="space-y-1.5 max-h-[340px] overflow-y-auto pr-1">
                      {currentRun.cases.map((c) => (
                        <div key={c.case_id} className="rounded-md border p-2.5 text-xs space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium leading-snug break-words">
                              <span className="font-mono text-muted-foreground mr-1.5">{c.case_id}</span>
                              {c.title}
                            </span>
                            <div className="flex items-center gap-1.5 shrink-0">
                              <span className="font-mono text-[11px] text-muted-foreground">{c.duration_ms}ms</span>
                              <Badge variant={outcomeBadgeVariant(c.outcome)} className="text-[10px]">{c.outcome}</Badge>
                            </div>
                          </div>
                          {c.reasons?.length > 0 && (
                            <p className="text-destructive leading-relaxed break-words">{c.reasons.join('；')}</p>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </CardContent>
            </>
          )}
        </Card>
      </div>

      {/* ZONE 3: Clean Tabs for Prebuilt Patrol Suites & Slow-Track Explorer (No giant wall crowding first screen!) */}
      {activePack && (
        <Tabs defaultValue="suites" className="w-full">
          <TabsList>
            <TabsTrigger value="suites">常用巡检与回归套件（{visibleSuites.length}）</TabsTrigger>
            <TabsTrigger value="explore">AI 自主页面探索（Slow Track）</TabsTrigger>
          </TabsList>

          <TabsContent value="suites" className="mt-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {visibleSuites.map((suite) => (
                <Card key={suite.suite_id} className="flex flex-col justify-between">
                  <CardHeader className="pb-2 space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <Badge variant={suite.risk_level === 'L0' ? 'secondary' : 'outline'} className="text-[11px]">
                        {suite.risk_level === 'L0' ? 'L0 自动免批' : `${suite.risk_level} 受控确认`}
                      </Badge>
                      <span className="text-xs text-muted-foreground">
                        {CATEGORY_LABEL[suite.category] ?? suite.category} · {suite.step_count} 步
                      </span>
                    </div>
                    <CardTitle className="text-sm leading-snug break-words">{suite.name}</CardTitle>
                    <CardDescription className="text-xs leading-relaxed line-clamp-2 break-words">
                      {suite.description}
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="flex items-center justify-between gap-2 pt-2">
                    <div className="flex flex-wrap gap-1">
                      {suite.tags.slice(0, 3).map((tag) => (
                        <Badge key={tag} variant="outline" className="text-[10px] font-normal">
                          {tag}
                        </Badge>
                      ))}
                    </div>
                    <Button
                      size="sm"
                      variant={suite.risk_level === 'L0' ? 'default' : 'outline'}
                      disabled={runningSuite !== null}
                      onClick={() => void executeSuite(suite)}
                    >
                      {runningSuite === suite.suite_id ? (
                        <Loader2 className="mr-1.5 size-3.5 animate-spin" />
                      ) : (
                        <Play className="mr-1.5 size-3.5" />
                      )}
                      {isBusinessSuite(activePack, suite.suite_id) ? '选择核验目标' : '立即执行'}
                    </Button>
                  </CardContent>
                </Card>
              ))}
            </div>
          </TabsContent>

          <TabsContent value="explore" className="mt-4">
            <Card>
              <CardHeader className="pb-2 space-y-1">
                <CardTitle className="flex items-center gap-2 text-sm">
                  <Search className="size-4 text-primary" />
                  AI 自主探索页面（Playwright + DeepSeek V4 多模态视觉巡检）
                </CardTitle>
                <CardDescription className="text-xs leading-relaxed">
                  在安全白名单域内自动关闭遮挡弹窗、点击安全只读 Tab 并截取真实截图，由视觉模型自动发现占位文案、破图、排版错位与 Console/HTTP 报错；发起后直接进入上方实况面板。
                </CardDescription>
              </CardHeader>
              <CardContent className="flex flex-wrap items-end gap-3">
                <div className="flex-1 min-w-[260px] space-y-1">
                  <Label htmlFor="explore-url" className="text-xs">起始页面 URL</Label>
                  <Input
                    id="explore-url"
                    value={exploreUrl}
                    onChange={(e) => setExploreUrl(e.target.value)}
                    placeholder="https://app.example.test/"
                  />
                </div>
                <div className="w-28 space-y-1">
                  <Label htmlFor="explore-pages" className="text-xs">探索页数上限</Label>
                  <Input
                    id="explore-pages"
                    type="number"
                    min={1}
                    max={15}
                    value={exploreMaxPages}
                    onChange={(e) => setExploreMaxPages(Math.max(1, Math.min(15, Number(e.target.value) || 5)))}
                  />
                </div>
                <Button onClick={() => void handleExplore()} disabled={exploring}>
                  {exploring ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <Globe className="mr-1.5 size-4" />}
                  启动 AI 自主探索
                </Button>
              </CardContent>
            </Card>
          </TabsContent>
        </Tabs>
      )}
    </div>
  )
}
