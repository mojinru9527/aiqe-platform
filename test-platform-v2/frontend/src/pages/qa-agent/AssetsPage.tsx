import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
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
import { CheckCircle2, Code2, FlaskConical, GitCompare, Loader2, Play, Save, Sparkles } from '@/lib/icons'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import {
  compileQaCase,
  computeSwaggerDiff,
  fetchCompiledCases,
  fetchQaPackDetail,
  fetchQaPacks,
  fetchQaSources,
  promoteCompiledCase,
  sandboxRunCompiledCase,
  saveQaPackSuite,
  trialQaStep,
  type QaCompiledCase,
  type QaPackDetail,
  type QaPackSummary,
  type QaProjectSources,
  type SwaggerDiffResult,
} from '@/api/qaAgent'

export default function AssetsPage() {
  useDocumentTitle('测试资产库 · AI 用例编译工坊')
  const [searchParams] = useSearchParams()
  const [tab, setTab] = useState(searchParams.get('tab') || 'suites')
  const [packs, setPacks] = useState<QaPackSummary[]>([])
  const [packSlug, setPackSlug] = useState('demo-webapp')
  const [packDetail, setPackDetail] = useState<QaPackDetail | null>(null)
  const [selectedSuiteId, setSelectedSuiteId] = useState('')
  const [yamlDraft, setYamlDraft] = useState('')
  const [savingSuite, setSavingSuite] = useState(false)

  // Phase 3: AI Compiler state + Project DB Sources
  const [goal, setGoal] = useState('')
  const [baselineSpec, setBaselineSpec] = useState('')
  const [candidateSpec, setCandidateSpec] = useState('')
  const [diffResult, setDiffResult] = useState<SwaggerDiffResult | null>(null)
  const [requirementText, setRequirementText] = useState('')
  const [sources, setSources] = useState<QaProjectSources>({ endpoints: [], requirements: [], lanhu_jobs: [] })
  const [selectedEndpointIds, setSelectedEndpointIds] = useState<number[]>([])
  const [selectedRequirementId, setSelectedRequirementId] = useState<string>('')
  const [selectedLanhuJobId, setSelectedLanhuJobId] = useState<string>('')
  const [targetPageUrl, setTargetPageUrl] = useState('')
  const [allowFallback, setAllowFallback] = useState(true)
  const [compiling, setCompiling] = useState(false)
  const [compiledList, setCompiledList] = useState<QaCompiledCase[]>([])
  const [busyCaseId, setBusyCaseId] = useState<string | null>(null)
  const [trialingStepKey, setTrialingStepKey] = useState<string | null>(null)

  const loadPack = async (slug: string) => {
    try {
      const [detail, compiled, src] = await Promise.all([
        fetchQaPackDetail(slug),
        fetchCompiledCases(slug),
        fetchQaSources(slug).catch(() => ({ endpoints: [], requirements: [], lanhu_jobs: [] })),
      ])
      setPackDetail(detail)
      setCompiledList(compiled)
      setSources(src)
      setSelectedEndpointIds([])
      setSelectedRequirementId('')
      setSelectedLanhuJobId('')
      const firstId = Object.keys(detail.suite_details)[0] ?? ''
      setSelectedSuiteId(firstId)
      setYamlDraft(firstId ? detail.suite_details[firstId].yaml : '')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '加载配置包资产失败')
    }
  }

  useEffect(() => {
    void fetchQaPacks().then((list) => {
      setPacks(list)
      const initial = list.find((p) => p.slug === 'demo-webapp')?.slug ?? list[0]?.slug ?? ''
      if (initial) {
        setPackSlug(initial)
        void loadPack(initial)
      }
    })
  }, [])

  const onChangeSuite = (sid: string) => {
    setSelectedSuiteId(sid)
    setYamlDraft(packDetail?.suite_details[sid]?.yaml ?? '')
  }

  const handleSaveSuite = async () => {
    if (!packSlug || !yamlDraft.trim()) return
    setSavingSuite(true)
    try {
      const res = await saveQaPackSuite(packSlug, yamlDraft)
      toast.success(`已保存声明式套件：${res.name}`)
      await loadPack(packSlug)
      setSelectedSuiteId(res.suite_id)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存 YAML 失败')
    } finally {
      setSavingSuite(false)
    }
  }

  const handleDiff = async () => {
    if (!candidateSpec.trim()) {
      toast.error('请粘贴新版 Swagger / OpenAPI JSON 或 YAML')
      return
    }
    try {
      const res = await computeSwaggerDiff(baselineSpec, candidateSpec)
      setDiffResult(res)
      toast.success(`解析完成：新增 ${res.added_count} 个端点，变更 ${res.modified_count} 个端点`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Swagger Diff 解析失败')
    }
  }

  const handleCompile = async () => {
    if (!goal.trim()) {
      toast.error('请填写本次测试目标')
      return
    }
    setCompiling(true)
    try {
      const inlineEndpoints = diffResult
        ? [...diffResult.added, ...diffResult.modified]
        : undefined
      const created = await compileQaCase({
        pack_slug: packSlug,
        goal: goal.trim(),
        source_type: diffResult ? 'swagger_diff' : selectedLanhuJobId ? 'lanhu' : requirementText.trim() || selectedRequirementId ? 'requirement' : 'swagger_diff',
        source_ref: diffResult
          ? `swagger_diff:+${diffResult.added_count}/~${diffResult.modified_count}`
          : selectedLanhuJobId
            ? `lanhu_job:${selectedLanhuJobId}`
            : selectedRequirementId
              ? `requirement:${selectedRequirementId}`
              : 'project_contracts',
        endpoint_ids: selectedEndpointIds.length > 0 ? selectedEndpointIds : undefined,
        inline_endpoints: inlineEndpoints,
        requirement_text: requirementText,
        requirement_id: selectedRequirementId ? Number(selectedRequirementId) : undefined,
        lanhu_job_id: selectedLanhuJobId ? Number(selectedLanhuJobId) : undefined,
        target_page_url: targetPageUrl.trim() || undefined,
        allow_deterministic_fallback: allowFallback,
      })
      setCompiledList((prev) => [created, ...prev])
      toast.success('已编译为可直接执行的声明式 YAML 场景，可立即沙箱试跑！')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'AI 编译失败')
    } finally {
      setCompiling(false)
    }
  }

  const handleSandbox = async (item: QaCompiledCase) => {
    setBusyCaseId(item.id)
    try {
      const res = await sandboxRunCompiledCase(item.id)
      setCompiledList((prev) => prev.map((c) => (c.id === item.id ? res.compiled : c)))
      toast.success(`沙箱试跑完成：${res.run.outcome}（通过 ${res.run.passed_cases}/${res.run.total_cases}）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '沙箱试跑失败')
    } finally {
      setBusyCaseId(null)
    }
  }

  const handlePromote = async (item: QaCompiledCase) => {
    setBusyCaseId(item.id)
    try {
      const promoted = await promoteCompiledCase(item.id, { review_note: '人工审核预期通过并固化入库' })
      setCompiledList((prev) => prev.map((c) => (c.id === item.id ? promoted : c)))
      await loadPack(packSlug)
      toast.success(`已一键固化到 ${packSlug} 声明式套件库（${promoted.promoted_suite_id}）！`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '固化入库失败')
    } finally {
      setBusyCaseId(null)
    }
  }

  const handleTrialStep = async (suiteId: string, stepId: string) => {
    const key = `${suiteId}:${stepId}`
    setTrialingStepKey(key)
    try {
      const run = await trialQaStep(packSlug, suiteId, stepId)
      if (run.outcome === 'PASS') {
        toast.success(`单步试跑 ${stepId} 通过（${run.passed_cases}/${run.total_cases}）`)
      } else {
        toast.warning(`单步试跑 ${stepId} 结果：${run.outcome}`)
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '单步试跑失败')
    } finally {
      setTrialingStepKey(null)
    }
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="测试资产库与 AI 用例编译工坊"
        description="统一管理声明式 YAML 场景；通过 Swagger 变更与蓝湖需求由 Gemini 直接编译可执行测试、沙箱试跑并一键固化入库。"
      >
        <Select value={packSlug} onValueChange={(v) => { setPackSlug(v); void loadPack(v) }}>
          <SelectTrigger className="w-[240px]" aria-label="选择项目包">
            <SelectValue placeholder="选择项目配置包" />
          </SelectTrigger>
          <SelectContent>
            {packs.map((p) => <SelectItem key={p.slug} value={p.slug}>{p.display_name}</SelectItem>)}
          </SelectContent>
        </Select>
      </PageHeader>

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="tree">业务模块全景树</TabsTrigger>
          <TabsTrigger value="suites">声明式场景库（YAML）</TabsTrigger>
          <TabsTrigger value="compile">AI 变更编译工坊</TabsTrigger>
        </TabsList>

        <TabsContent value="tree" className="mt-4 space-y-4">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-start">
            <Card className="lg:col-span-5 min-w-0">
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">已确认业务规则与接口契约</CardTitle>
                <CardDescription className="text-xs">统一聚合业务 Oracle 规则、OpenAPI 契约与跨端一致性套件。</CardDescription>
              </CardHeader>
              <CardContent className="space-y-3 text-xs">
                <div>
                  <p className="font-semibold mb-1">业务 Oracle 规则（{packDetail?.sources.business_rules.length ?? 0}）</p>
                  <ul className="space-y-1">
                    {(packDetail?.sources.business_rules ?? []).map((r) => (
                      <li key={r.id} className="rounded border bg-muted/20 p-2">
                        <span className="font-medium">{r.title}</span>
                        <p className="text-muted-foreground">{r.detail}</p>
                      </li>
                    ))}
                    {(packDetail?.sources.business_rules.length ?? 0) === 0 && <li className="text-muted-foreground">暂无业务规则</li>}
                  </ul>
                </div>
                <div>
                  <p className="font-semibold mb-1">项目 OpenAPI 契约端点（{sources.endpoints.length}）</p>
                  <div className="max-h-48 overflow-auto space-y-1">
                    {sources.endpoints.slice(0, 20).map((ep, idx) => (
                      <div key={`${ep.method}-${ep.path}-${idx}`} className="flex items-center gap-1.5 rounded border px-2 py-1">
                        <Badge variant="outline" className="text-[10px] shrink-0">{ep.method}</Badge>
                        <span className="truncate font-mono text-[11px]">{ep.path}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </CardContent>
            </Card>

            <Card className="lg:col-span-7 min-w-0">
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">按模块分组的声明式场景（支持单步试跑）</CardTitle>
                <CardDescription className="text-xs">点击任意步骤右侧「单步试跑」可立即在测试环境独立验证该检查点。</CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                {Object.values(packDetail?.suite_details ?? {}).map((suite) => (
                  <div key={suite.suite_id} className="rounded-lg border p-3 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-semibold">{suite.name}</span>
                        <Badge variant="outline" className="text-[10px]">{suite.category}</Badge>
                        <Badge variant={suite.risk_level === 'L0' ? 'secondary' : 'outline'} className="text-[10px]">{suite.risk_level}</Badge>
                      </div>
                      <Button size="sm" variant="ghost" className="h-6 px-2 text-xs" onClick={() => { onChangeSuite(suite.suite_id); setTab('suites') }}>
                        编辑 YAML
                      </Button>
                    </div>
                    <div className="divide-y rounded border bg-muted/10">
                      {(suite.steps ?? []).map((st) => {
                        const key = `${suite.suite_id}:${st.id}`
                        const busy = trialingStepKey === key
                        return (
                          <div key={st.id} className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-xs">
                            <div className="min-w-0 truncate">
                              <span className="font-mono font-medium mr-1.5">{st.id}</span>
                              <span>{st.title}</span>
                              <Badge variant="outline" className="ml-1.5 text-[10px]">{st.kind}</Badge>
                            </div>
                            <Button size="sm" variant="outline" className="h-6 px-2 text-[11px] shrink-0" disabled={busy} onClick={() => void handleTrialStep(suite.suite_id, st.id)}>
                              {busy ? <Loader2 className="size-3 animate-spin" /> : <Play className="mr-1 size-3" />}
                              单步试跑
                            </Button>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                ))}
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="suites" className="mt-4 space-y-4">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-start">
            <Card className="lg:col-span-4 min-w-0 lg:sticky lg:top-4">
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">已固化套件（{packDetail?.suite_count ?? 0}）</CardTitle>
              </CardHeader>
              <CardContent className="space-y-1.5">
                {(packDetail?.suites ?? []).map((s) => (
                  <button
                    key={s.suite_id}
                    type="button"
                    onClick={() => onChangeSuite(s.suite_id)}
                    className={`w-full rounded-md border p-2.5 text-left transition-colors ${
                      selectedSuiteId === s.suite_id ? 'border-primary bg-muted/70' : 'hover:bg-muted/40'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium">{s.name}</span>
                      <Badge variant="outline" className="text-[10px]">{s.risk_level}</Badge>
                    </div>
                    <p className="mt-1 text-xs text-muted-foreground">{s.suite_id} · {s.step_count} 步</p>
                  </button>
                ))}
              </CardContent>
            </Card>

            <Card className="lg:col-span-8">
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle className="flex items-center gap-2 text-sm">
                    <Code2 className="size-4" />
                    声明式 YAML 编辑器（无需改后端 Python 代码）
                  </CardTitle>
                  <CardDescription className="text-xs">保存时自动过 Schema 与 TargetPolicy 安全边界校验。</CardDescription>
                </div>
                <Button size="sm" onClick={() => void handleSaveSuite()} disabled={savingSuite || !yamlDraft.trim()}>
                  {savingSuite ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Save className="mr-1.5 size-3.5" />}
                  保存套件
                </Button>
              </CardHeader>
              <CardContent>
                <textarea
                  aria-label="声明式场景 YAML"
                  rows={22}
                  spellCheck={false}
                  className="w-full rounded-md border bg-muted/20 p-3 font-mono text-xs leading-relaxed"
                  value={yamlDraft}
                  onChange={(e) => setYamlDraft(e.target.value)}
                />
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="compile" className="mt-4 space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Sparkles className="size-4 text-primary" />
                蓝湖需求 / Swagger 变更 → AI 编译可执行 YAML 用例
              </CardTitle>
              <CardDescription className="text-xs">
                输入变更目标、粘贴 Swagger Diff 或蓝湖需求文本，AI 直接编译成带业务断言的可执行声明式 YAML，沙箱试跑通过后一键固化。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <Label htmlFor="compile-goal">本次测试目标（例如：验收 16.0.0 篮球赛事详情与交易模块接口）</Label>
                <Input
                  id="compile-goal"
                  className="mt-1"
                  value={goal}
                  onChange={(e) => setGoal(e.target.value)}
                  placeholder="输入本次提测需求或接口变更目标…"
                />
              </div>

              {/* Project DB Imported Sources Picker */}
              {(sources.endpoints.length > 0 || sources.requirements.length > 0 || sources.lanhu_jobs.length > 0) && (
                <div className="rounded-lg border bg-muted/15 p-3 space-y-3 text-xs">
                  <p className="font-semibold">
                    项目已导入契约与蓝湖资产（可直接勾选喂给 AI 编译，无需手动复制）：
                  </p>
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    {sources.requirements.length > 0 && (
                      <div>
                        <Label htmlFor="src-req" className="text-xs">关联需求文档（{sources.requirements.length}）</Label>
                        <select
                          id="src-req"
                          className="mt-1 h-8 w-full rounded-md border bg-background px-2 text-xs"
                          value={selectedRequirementId}
                          onChange={(e) => setSelectedRequirementId(e.target.value)}
                        >
                          <option value="">不关联</option>
                          {sources.requirements.map((r) => (
                            <option key={r.id} value={String(r.id)}>#{r.id} {r.title}</option>
                          ))}
                        </select>
                      </div>
                    )}
                    {sources.lanhu_jobs.length > 0 && (
                      <div>
                        <Label htmlFor="src-lanhu" className="text-xs">关联蓝湖解析任务（{sources.lanhu_jobs.length}）</Label>
                        <select
                          id="src-lanhu"
                          className="mt-1 h-8 w-full rounded-md border bg-background px-2 text-xs"
                          value={selectedLanhuJobId}
                          onChange={(e) => setSelectedLanhuJobId(e.target.value)}
                        >
                          <option value="">不关联</option>
                          {sources.lanhu_jobs.map((j) => (
                            <option key={j.id} value={String(j.id)}>#{j.id} {j.name} ({j.status})</option>
                          ))}
                        </select>
                      </div>
                    )}
                  </div>
                  {sources.endpoints.length > 0 && (
                    <div className="space-y-1.5">
                      <p className="text-muted-foreground">
                        已识别接口端点（{sources.endpoints.length} 条，已勾选 {selectedEndpointIds.length} 条；不勾选时默认自动取前 30 条）：
                      </p>
                      <div className="max-h-32 overflow-auto grid grid-cols-1 gap-1 sm:grid-cols-2">
                        {sources.endpoints.slice(0, 24).map((ep, idx) => {
                          const epId = ep.id
                          const checked = epId != null && selectedEndpointIds.includes(epId)
                          return (
                            <label key={`${ep.method}-${ep.path}-${idx}`} className="flex items-center gap-1.5 truncate rounded border bg-background px-2 py-1">
                              {epId != null && (
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={(e) => {
                                    setSelectedEndpointIds((prev) =>
                                      e.target.checked ? [...prev, epId] : prev.filter((id) => id !== epId),
                                    )
                                  }}
                                />
                              )}
                              <Badge variant="outline" className="text-[10px] shrink-0">{ep.method}</Badge>
                              <span className="truncate font-mono text-[11px]">{ep.path}</span>
                            </label>
                          )
                        })}
                      </div>
                    </div>
                  )}
                </div>
              )}

              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div>
                  <Label htmlFor="base-openapi">旧版 Swagger / OpenAPI（可选，用于计算 Diff）</Label>
                  <textarea
                    id="base-openapi"
                    rows={5}
                    className="mt-1 w-full rounded-md border bg-background p-2 font-mono text-xs"
                    placeholder='{"paths": {...}}'
                    value={baselineSpec}
                    onChange={(e) => setBaselineSpec(e.target.value)}
                  />
                </div>
                <div>
                  <Label htmlFor="cand-openapi">新版 Swagger / OpenAPI（JSON 或 YAML）</Label>
                  <textarea
                    id="cand-openapi"
                    rows={5}
                    className="mt-1 w-full rounded-md border bg-background p-2 font-mono text-xs"
                    placeholder='{"paths": {"/camel-service/ee/basketball/detail": {"get": {"summary": "篮球详情"}}}}'
                    value={candidateSpec}
                    onChange={(e) => setCandidateSpec(e.target.value)}
                  />
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-3">
                <Button variant="outline" size="sm" onClick={() => void handleDiff()}>
                  <GitCompare className="mr-1.5 size-4" />
                  计算 Swagger 变更 Diff
                </Button>
                {diffResult && (
                  <span className="text-xs text-muted-foreground">
                    新增 <strong>{diffResult.added_count}</strong> · 修改 <strong>{diffResult.modified_count}</strong> · 删除 {diffResult.removed_count}
                  </span>
                )}
              </div>

              <div>
                <Label htmlFor="compile-dom-url">目标页面 URL（可选：自动抓取实时 DOM/A11y 元素辅助 AI 生成真实选择器）</Label>
                <Input
                  id="compile-dom-url"
                  className="mt-1"
                  value={targetPageUrl}
                  onChange={(e) => setTargetPageUrl(e.target.value)}
                  placeholder="例如：https://app.example.test/dashboard"
                />
              </div>

              <div>
                <Label htmlFor="lanhu-req">蓝湖需求 / 产品规则补充（可选）</Label>
                <textarea
                  id="lanhu-req"
                  rows={4}
                  className="mt-1 w-full rounded-md border bg-background p-2 text-xs"
                  placeholder="粘贴蓝湖原型文字、需求说明或业务预期，AI 会自动将其转为断言…"
                  value={requirementText}
                  onChange={(e) => setRequirementText(e.target.value)}
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="flex items-center gap-2 text-xs text-muted-foreground">
                  <input type="checkbox" checked={allowFallback} onChange={(e) => setAllowFallback(e.target.checked)} />
                  当 AI 模型暂未配通时，允许回退到 OpenAPI 契约规则离线编译器
                </label>
                <Button onClick={() => void handleCompile()} disabled={compiling || !goal.trim()}>
                  {compiling ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <Sparkles className="mr-1.5 size-4" />}
                  {compiling ? 'AI 正在编译可执行 YAML…' : 'AI 编译可执行 YAML'}
                </Button>
              </div>
            </CardContent>
          </Card>

          {/* Compiled Cases List */}
          <div className="space-y-3">
            {compiledList.map((item) => {
              const busy = busyCaseId === item.id
              return (
                <Card key={item.id}>
                  <CardHeader className="pb-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <CardTitle className="text-sm">{item.goal}</CardTitle>
                        <Badge variant={item.status === 'PROMOTED' ? 'secondary' : 'outline'}>{item.status}</Badge>
                        {item.sandbox_status !== 'NOT_RUN' && (
                          <Badge variant="outline">沙箱：{item.sandbox_status}</Badge>
                        )}
                      </div>
                      <div className="flex gap-2">
                        <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleSandbox(item)}>
                          {busy ? <Loader2 className="mr-1 size-3.5 animate-spin" /> : <Play className="mr-1 size-3.5" />}
                          一键沙箱试跑
                        </Button>
                        <Button size="sm" disabled={busy || item.status === 'PROMOTED'} onClick={() => void handlePromote(item)}>
                          <CheckCircle2 className="mr-1 size-3.5" />
                          {item.status === 'PROMOTED' ? `已固化 (${item.promoted_suite_id})` : '一键固化入库'}
                        </Button>
                      </div>
                    </div>
                    <CardDescription className="text-xs">
                      来源：{item.source_ref} · 引擎：{String(item.model_meta?.model || 'AI')}
                    </CardDescription>
                  </CardHeader>
                  <CardContent>
                    <pre className="max-h-60 overflow-auto rounded-md border bg-muted/20 p-2.5 font-mono text-xs">{item.yaml_spec}</pre>
                  </CardContent>
                </Card>
              )
            })}
          </div>
        </TabsContent>
      </Tabs>

      {/* Scheme A progressive compatibility strip */}
      <Card className="bg-muted/20">
        <CardContent className="flex flex-wrap items-center justify-between gap-2 py-3 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <FlaskConical className="size-3.5" />
            方案 A 渐进过渡：旧版独立手工资产页已从主导航隐藏，按需仍可直达：
          </span>
          <div className="flex flex-wrap gap-3">
            <Link className="text-primary hover:underline" to="/apitest">旧版接口测试</Link>
            <Link className="text-primary hover:underline" to="/testcase">旧版用例库</Link>
            <Link className="text-primary hover:underline" to="/uitest">旧版 UI 脚本</Link>
            <Link className="text-primary hover:underline" to="/requirement">旧版需求文档</Link>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
