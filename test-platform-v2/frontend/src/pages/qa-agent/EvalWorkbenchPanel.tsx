import { useCallback, useEffect, useState } from 'react'
import { useAuthStore } from '@/stores/auth'
import { LogoutEvidence, SwitchEvidence } from './LogoutEvidence'
import { LanguageEvidence } from './LanguageEvidence'
import { toast } from 'sonner'
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/ui'
import { CheckCircle2, Play, Plus, RefreshCw, ShieldCheck, Sparkles } from '@/lib/icons'
import {
  addEvalItem,
  applyKnowledgePatch,
  approveAndDispatchEvalSet,
  createRetest,
  generateEvalSet,
  getEvalSetDetail,
  getEvalScreenshot,
  listEvalSets,
  recordManualOutcome,
  type ManualOutcome,
  syncEvalSetRuns,
  updateEvalItem,
  waiveEvalItem,
  type EvalItemRecord,
  type EvalSetDetail,
  type EvalSetSummary,
} from '@/api/evalSets'

interface Props {
  packSlug: string
  selectedClients: string[]
}

function verdictVariant(verdict: string): 'default' | 'secondary' | 'destructive' | 'outline' {
  if (verdict === 'GO') return 'default'
  if (verdict === 'CONDITIONAL_GO') return 'secondary'
  if (verdict === 'NO_GO') return 'destructive'
  return 'outline'
}

async function readContract(file?: File) {
  if (!file) return undefined
  if (file.size > 2_000_000) throw new Error('单份 OpenAPI 文档不能超过 2 MB')
  try {
    return JSON.parse(await file.text()) as Record<string, unknown>
  } catch {
    throw new Error('请上传有效的 OpenAPI 3 JSON 文档')
  }
}

function RegressionScope({ detail }: { detail: EvalSetDetail }) {
  const plan = detail.source_refs?.strategy
  if (!plan) return null
  const { git, api, history, risks } = plan
  return (
    <section aria-label="回归策略" className="rounded-md border p-3 text-xs space-y-2 break-all">
      <div className="flex flex-wrap gap-2 items-center">
        <strong>回归策略</strong>
        <Badge variant="outline">{risks.length} 项补充核验</Badge>
        <span>Git {git.files ? git.files.length + ' 个文件' : '未提供'}</span>
        <span>接口 {api.changes ? api.changes.length + ' 项变化' : '未提供'}</span>
        <span>历史缺陷命中 {history.length}/{plan.scanned}</span>
      </div>
      <p>建议顺序 · {plan.order.join(' → ')}</p>
      <details>
        <summary className="cursor-pointer">影响依据与未覆盖风险</summary>
        <p>需求与关联模块 · {plan.topics.join('、') || '未识别模块'}</p>
        {git.base && <p>提交范围 · {git.base} → {git.head}</p>}
        {api.before && <p>接口文档摘要 · {api.before} → {api.after}</p>}
        {risks.map(r => (
          <div key={r.item_code} className="border-t py-2 space-y-1">
            <Badge variant={r.priority === 'P0' ? 'destructive' : 'outline'}>{r.priority}</Badge>
            {' '}{r.item_code} · {r.source} · {r.reason}
            <p>{r.expected} · {r.clients.join('、')}</p>
            <p>依据 · {r.refs.join('、')}</p>
            {!!r.supports.length && <p>关联项 · {r.supports.join('、')}，仍需独立核验</p>}
          </div>
        ))}
        {plan.skipped.map(v => <p key={v.ref}>{v.ref} · {v.reason}</p>)}
      </details>
    </section>
  )
}

export default function EvalWorkbenchPanel({ packSlug, selectedClients }: Props) {
  const canExecute = useAuthStore((s) => s.hasPerm('mission:execute'))
  const [manualOnly, setManualOnly] = useState(false)
  const [history, setHistory] = useState<EvalSetSummary[]>([])
  const [active, setActive] = useState<EvalSetDetail | null>(null)
  const [base, setBase] = useState('')
  const [head, setHead] = useState('')
  const [before, setBefore] = useState<File>()
  const [after, setAfter] = useState<File>()
  const [reqText, setReqText] = useState('')
  const [targetVersion, setTargetVersion] = useState('14.2.0')
  const [scopeProfile, setScopeProfile] = useState<'lite' | 'standard' | 'full'>('standard')
  const [generating, setGenerating] = useState(false)
  const [dispatching, setDispatching] = useState(false)
  const [waiveTarget, setWaiveTarget] = useState<EvalItemRecord | null>(null)
  const [waiveType, setWaiveType] = useState<'risk_waive' | 'update_spec'>('risk_waive')
  const [waiveReason, setWaiveReason] = useState('')
  const [waiveApprover, setWaiveApprover] = useState('')
  const [waiveAutoDefect, setWaiveAutoDefect] = useState(true)
  const [syncingRuns, setSyncingRuns] = useState(false)
  const [showAddForm, setShowAddForm] = useState(false)
  const [newDim, setNewDim] = useState('boundary_negative')
  const [newPrio, setNewPrio] = useState<'P0' | 'P1' | 'P2'>('P1')
  const [newTitle, setNewTitle] = useState('')
  const [newOracle, setNewOracle] = useState('')
  const [newChecks, setNewChecks] = useState('')
  const [newProposeKb, setNewProposeKb] = useState(true)

  const loadHistory = useCallback(async (selectFirst = false) => {
    try {
      const list = await listEvalSets(15)
      setHistory(list)
      if (selectFirst && list.length > 0) {
        const detail = await getEvalSetDetail(list[0].id)
        setActive(detail)
      }
    } catch {
      // ignore if user lacks permission
    }
  }, [])

  useEffect(() => {
    void loadHistory(true)
  }, [loadHistory])

  const handleGenerate = async (mobile = false) => {
    if (!mobile && reqText.trim().length < 4) {
      toast.error('请先粘贴或输入本次新需求描述')
      return
    }
    setGenerating(true)
    try {
      if (!mobile && (!!base.trim() !== !!head.trim() || !!before !== !!after)) {
        throw new Error('请成对提供 Git 提交或 OpenAPI 文件')
      }
      const created = await generateEvalSet({
        ...(!mobile && base.trim() ? { git_base: base.trim(), git_head: head.trim() } : {}),
        ...(!mobile && before ? { openapi_before: await readContract(before), openapi_after: await readContract(after) } : {}),
        pack_slug: packSlug || 'demo-webapp',
        requirement_text: mobile ? '' : reqText.trim(),
        target_version: targetVersion.trim(),
        scope_profile: mobile ? 'mobile_h5' : scopeProfile,
        target_clients: mobile ? ['android_real_chrome', 'ios_real_safari'] : ['api', ...selectedClients],
        use_ai: !mobile,
      })
      setActive(created)
      toast.success(`已生成 ${mobile ? '双端 H5' : '7 维'}评测集 #${created.id}（自检质量分 ${created.quality_score}）`)
      const list = await listEvalSets(15)
      setHistory(list)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '生成评测集失败')
    } finally {
      setGenerating(false)
    }
  }

  const handleDeleteItem = async (item: EvalItemRecord, proposeKbPatch: boolean) => {
    if (!active) return
    try {
      const updated = await updateEvalItem(active.id, item.id, {
        review_action: 'deleted',
        review_note: proposeKbPatch ? '审核移除并同步标记旧知识过时' : '审核移除',
        propose_kb_patch: proposeKbPatch,
      })
      setActive(updated)
      toast.success(`已移除 ${item.item_code}${proposeKbPatch ? ' 并生成知识库更新草案' : ''}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '更新评测项失败')
    }
  }

  const handleRetest = async () => {
    if (!active || dispatching) return
    setDispatching(true)
    try {
      setActive(await createRetest(active.id))
      setWaiveTarget(null)
      await loadHistory()
      toast.success('已复制为待审核的复测草稿，原始记录保留')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '创建复测草稿失败')
    } finally {
      setDispatching(false)
    }
  }

  const handleApproveAndDispatch = async () => {
    if (!active) return
    setDispatching(true)
    try {
      const targets = active.status === 'approved_frozen' || active.scope_profile === 'mobile_h5' || active.source_refs?.required_stages ? [] : selectedClients
      const updated = await approveAndDispatchEvalSet(active.id, {
        async_mode: true,
        client_override: targets.length === 1 && targets[0] !== 'desktop_chromium' ? targets[0] : undefined,
        client_targets: targets,
      })
      setActive(updated)
      toast.success(`评测集 #${updated.id} 已批准冻结并自动派发多端执行`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '批准派发失败')
    } finally {
      setDispatching(false)
    }
  }

  const handleSyncRuns = async () => {
    if (!active) return
    setSyncingRuns(true)
    try {
      const updated = await syncEvalSetRuns(active.id)
      setActive(updated)
      toast.success(`已同步最新执行状态，当前放行结论：${updated.release_verdict}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '同步执行结果失败')
    } finally {
      setSyncingRuns(false)
    }
  }

  const handleAddHumanItem = async () => {
    if (!active || !newTitle.trim() || !newOracle.trim()) {
      toast.error('请填写补充评测项的标题与客观预期 Oracle')
      return
    }
    const checks = newChecks.split(/[,，；;]/).map((s) => s.trim()).filter(Boolean)
    if (!manualOnly && !checks.length) {
      toast.error('请填写自动检查条件，或选择仅人工执行')
      return
    }
    try {
      const updated = await addEvalItem(active.id, {
        dimension: newDim,
        title: newTitle.trim(),
        priority: newPrio,
        target_clients: selectedClients,
        execution_mode: manualOnly ? 'manual_only' : 'react_agent',
        oracle_expected: newOracle.trim(),
        oracle_checks: manualOnly ? [] : checks,
        propose_kb_patch: newProposeKb,
      })
      setActive(updated)
      setNewTitle('')
      setNewOracle('')
      setNewChecks('')
      setManualOnly(false)
      setShowAddForm(false)
      toast.success('已补充评测项并重新计算评测集质量分')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '手补评测项失败')
    }
  }

  const handleSubmitWaiver = async () => {
    if (!active || !waiveTarget || !waiveReason.trim()) {
      toast.error('请填写业务可接受理由或口径变更说明')
      return
    }
    try {
      const updated = await waiveEvalItem(active.id, waiveTarget.id, {
        waiver_type: waiveType,
        business_reason: waiveReason.trim(),
        approver_name: waiveApprover.trim(),
        ttl_days: 14,
        auto_create_defect: waiveType === 'risk_waive' ? waiveAutoDefect : false,
      })
      setActive(updated)
      setWaiveTarget(null)
      setWaiveReason('')
      setWaiveApprover('')
      toast.success(waiveType === 'risk_waive' ? '已签署风险豁免单（WAIVED_FAIL）并重算版本放行结论' : '已标记口径变更并生成知识库更新草案')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '提交豁免失败')
    }
  }

  const handlePatchDecision = async (patchId: number, decision: 'apply' | 'reject') => {
    if (!active) return
    try {
      const result = await applyKnowledgePatch(patchId, decision)
      if (result.retest_eval_set_id) {
        setActive(await getEvalSetDetail(result.retest_eval_set_id))
        await loadHistory()
        toast.success('新口径已获批，请审核复测草稿。原失败记录保留。')
        return
      }
      const refreshed = await getEvalSetDetail(active.id)
      setActive(refreshed)
      toast.success(decision === 'apply' ? '已将变更应用至知识库并完成版本切换' : '已拒绝该知识变更草案')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '处理知识变更草案失败')
    }
  }

  const qualityReady = active && active.quality_score >= 80 && !active.quality_breakdown?.missing_ac_ids?.length
  const editablePlan = active?.status === 'in_review' && active.scope_profile !== 'mobile_h5' && !active.source_refs?.required_stages
  const activeItems = (active?.items || []).filter((it) => it.review_action !== 'deleted')

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="text-base flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-primary" />
              资深测评师工作台（7 维评测集 · 双层打分 · 风险豁免 · 知识库演进）
            </CardTitle>
            <CardDescription>
              输入需求后先核对验收规则和必测端。可自动验证的规则按端取证，缺少依据的规则保留人工核验。
            </CardDescription>
          </div>
          <Button type="button" size="sm" variant="outline" onClick={() => void loadHistory()}>
            <RefreshCw className="h-3.5 w-3.5 mr-1" />
            刷新列表
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* Generator Bar */}
        <div className="rounded-md border p-3 space-y-2.5 bg-muted/10">
          <div className="flex flex-wrap gap-2">
            <Input
              aria-label="需求描述"
              value={reqText}
              onChange={(e) => setReqText(e.target.value)}
              placeholder="粘贴新需求要点或自然语言测试需求（支持多条需求拆解）..."
              className="flex-1 min-w-[240px] h-9 text-xs"
            />
            <Input
              aria-label="目标版本号"
              value={targetVersion}
              onChange={(e) => setTargetVersion(e.target.value)}
              placeholder="目标版本号"
              className="w-[110px] h-9 text-xs"
            />
            <Select value={scopeProfile} onValueChange={(v) => setScopeProfile(v as typeof scopeProfile)}>
              <SelectTrigger aria-label="评测范围" className="w-[140px] h-9 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="lite">Lite（热修 3 维）</SelectItem>
                <SelectItem value="standard">Standard（常规 6 维）</SelectItem>
                <SelectItem value="full">Full（发版 7 维全量）</SelectItem>
              </SelectContent>
            </Select>
            <Button type="button" size="sm" onClick={() => void handleGenerate()} disabled={generating}>
              <Sparkles className="h-3.5 w-3.5 mr-1" />
              {generating ? '生成中...' : '生成评测集'}
            </Button>
          </div>

          <details className="text-xs">
            <summary className="cursor-pointer">变更分析（可选）· 项目历史缺陷自动关联</summary>
            <div className="grid gap-2 md:grid-cols-2 mt-2">
              <label>Git 基线提交<Input value={base} onChange={e => setBase(e.target.value)} placeholder="项目仓库完整 SHA" /></label>
              <label>Git 目标提交<Input value={head} onChange={e => setHead(e.target.value)} placeholder="项目仓库完整 SHA" /></label>
              <label>基线 OpenAPI 3 JSON<Input type="file" accept=".json" onChange={e => setBefore(e.target.files?.[0])} /></label>
              <label>目标 OpenAPI 3 JSON<Input type="file" accept=".json" onChange={e => setAfter(e.target.files?.[0])} /></label>
            </div>
            <p>仅通用需求入口使用，Git 仓库由服务端按项目配置。请先移除文档中的凭据，单份上限 2 MB。</p>
          </details>
          {canExecute && (
            <div className="flex flex-wrap items-center gap-2 border-t pt-2 text-xs text-muted-foreground">
              <Button type="button" size="sm" variant="outline" onClick={() => void handleGenerate(true)} disabled={generating || dispatching}>
                生成双端 H5 验收集
              </Button>
              <span>Test5 · Android Chrome 和 iPhone Safari · 足球首页、篮球页、资讯首次加载与切换。生成后需审核派发。</span>
            </div>
          )}
          {history.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="text-muted-foreground">最近评测集：</span>
              {history.slice(0, 6).map((h) => (
                <Badge
                  key={h.id}
                  variant={active?.id === h.id ? 'default' : 'outline'}
                  className="cursor-pointer text-[11px]"
                  onClick={() => void getEvalSetDetail(h.id).then(setActive)}
                >
                  #{h.id} {h.title.slice(0, 18)} ({h.release_verdict})
                </Badge>
              ))}
            </div>
          )}
        </div>

        {active && (
          <div className="space-y-4">
            {active.source_refs?.source_clauses && <details className="text-xs">
              <summary>需求原文 · {active.source_refs.source_clauses.length} 段</summary>
              {active.source_refs.source_clauses.map((text, i) => <p key={i}>{i + 1}. {text}</p>)}
            </details>}
            {active.source_refs?.care && <section className="rounded-md border p-3 text-xs space-y-2">
              <strong>客服 {active.source_refs.care.scope?.v52 ? 'V5.2' : active.source_refs.care.scope?.v5 ? 'V5' : '专项'} · Test5</strong>
              <p>{!active.source_refs.care.smoke || active.source_refs.care.scope?.activity === 'none'
                ? '本轮不创建人工接待会话。'
                : active.source_refs.care.scope?.activity === 'forms'
                  ? '仅登录测试工作台并检查页面，不提交运营配置或新账号，不发起人工咨询。'
                  : '批准后可能使用专用测试坐席创建访客会话、收发测试消息并结束接待。'} 独立站结果不能证明主站已接入。</p>
              {active.source_refs.care.scope?.activity === 'translation' && <p>翻译专项会按用例使用独立访客或测试会员。核对来信、目标语、预览和实收，待语言复核的结果不计通过。</p>}
              {active.source_refs.care.defect_links && Object.keys(active.source_refs.care.defect_links).length > 0 && (
                <details>
                  <summary>历史工单与复核条件 · {Object.keys(active.source_refs.care.defect_links).length} 张</summary>
                  {Object.entries(active.source_refs.care.defect_links).map(([ticket, cases]) =>
                    <p key={ticket}>{ticket} · {Object.entries(cases).map(([id, focus]) => id + ' ' + focus).join('，')}</p>)}
                </details>
              )}
              {active.source_refs.care.regression_focus && Object.keys(active.source_refs.care.regression_focus).length > 0 && (
                <details><summary>漏检与冲突复核 · {Object.keys(active.source_refs.care.regression_focus).length} 项</summary>
                  {Object.entries(active.source_refs.care.regression_focus).map(([id, focus]) => <p key={id}>{id} · {focus}</p>)}
                </details>
              )}
              {active.source_refs.care.scope?.exchange && <p>执行双向对话和恢复检查。{active.source_refs.care.scope.extended && '含多访客、跨标签、草稿切换和历史翻页。受控专项最多三人同时排队。'}{active.source_refs.care.scope.mobile && '实机会在独立测试页发送消息。'}</p>}
              {active.source_refs.care.scope?.resume && <p>已允许沿用空闲测试访客。排队、接待中或有草稿时停止，保留旧记录。</p>}
              {active.source_refs.care.scope?.member_write && <p>使用两个 Test5 测试会员验证登录、退出、换号和历史合并。</p>}
              {!!active.source_refs.care.capability_gaps?.length && <details>
                <summary>Agent 暂不能独立执行 {active.source_refs.care.capability_gaps.length} 项</summary>
                <p>{active.source_refs.care.capability_gaps.join(' · ')}</p>
              </details>}
              <p>前置条件受阻 {active.quality_breakdown.blocked_dependencies} 项，历史结果不计入本次取证。</p>
              <details><summary>查看评审口径和适用范围</summary>
                {active.source_refs.care.rules.map(r => <p key={r.id}>{r.id} · {r.topic} · {r.rule} {r.boundary}</p>)}
              </details>
            </section>}
            <RegressionScope detail={active} />
            {/* Dual Score Summary */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="rounded-md border p-3 space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold">① 评测集自身质量自检分（审核前门禁）</span>
                  <Badge variant={qualityReady ? 'default' : 'destructive'}>
                    {active.quality_score} / 100
                  </Badge>
                </div>
                {active.quality_breakdown?.automatic_coverage != null && <p className="text-xs text-muted-foreground">
                  需求覆盖 {percent(active.quality_breakdown.requirement_coverage)} · 自动核验 {percent(active.quality_breakdown.automatic_coverage)} · 人工核验 {active.quality_breakdown.manual_count} 项
                </p>}
                {!qualityReady && <p className="text-xs text-destructive">质量分须达到 80 且覆盖全部验收点才能冻结。</p>}
                {active.quality_breakdown?.deductions && active.quality_breakdown.deductions.length > 0 ? (
                  <div className="text-[11px] text-muted-foreground space-y-0.5">
                    {active.quality_breakdown.deductions.map((d, i) => (
                      <div key={i}>{d}</div>
                    ))}
                  </div>
                ) : qualityReady && (
                  <div className="text-[11px] text-muted-foreground flex items-center gap-1">
                    <CheckCircle2 className="h-3.5 w-3.5 text-primary" />
                    质量自检达标
                  </div>
                )}
              </div>

              <div className="rounded-md border p-3 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold">② 版本放行结论与质量分（执行后）</span>
                  <div className="flex items-center gap-1.5">
                    <Badge variant={verdictVariant(active.release_verdict)}>{active.release_verdict}</Badge>
                    {active.release_score != null && (
                      <Badge variant="outline">{active.release_score} / 100</Badge>
                    )}
                  </div>
                </div>
                {active.release_breakdown?.coverage && <Coverage detail={active} />}
                {active.release_breakdown?.baseline_error && <p className="text-xs text-destructive">{active.release_breakdown.baseline_error}</p>}
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                  <span>
                    状态：{active.status} · 档位：{active.scope_profile} · 有效条目：{activeItems.length}
                  </span>
                  <div className="flex flex-wrap gap-1.5">
                    {editablePlan && (
                      <Button type="button" size="sm" variant="outline" onClick={() => setShowAddForm((v) => !v)}>
                        <Plus className="h-3.5 w-3.5 mr-1" />
                        手补评测项
                      </Button>
                    )}
                    {(active.status === 'running' || active.status === 'completed' || active.status === 'approved_frozen') && (
                      <Button type="button" size="sm" variant="outline" onClick={() => void handleSyncRuns()} disabled={syncingRuns}>
                        <RefreshCw className={`h-3.5 w-3.5 mr-1 ${syncingRuns ? 'animate-spin' : ''}`} />
                        {syncingRuns ? '同步中...' : '同步执行状态'}
                      </Button>
                    )}
                    {canExecute && ['running', 'completed', 'approved_frozen'].includes(active.status) && (
                      <Button type="button" size="sm" variant="outline" disabled={dispatching} onClick={() => void handleRetest()}>
                        新建复测草稿
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      onClick={() => void handleApproveAndDispatch()}
                      disabled={!canExecute || dispatching || !qualityReady || !activeItems.length || !['in_review', 'approved_frozen'].includes(active.status)}
                    >
                      <Play className="h-3.5 w-3.5 mr-1" />
                      {dispatching ? '派发中...' : '批准冻结并自动多端执行'}
                    </Button>
                  </div>
                </div>
              </div>
            </div>

            {/* Manual Add Item Form */}
            {showAddForm && editablePlan && (
              <div className="rounded-md border border-primary p-3 space-y-2 bg-muted/20 text-xs">
                <div className="font-semibold">人工补充遗漏评测项（可同步沉淀进知识库）</div>
                <div className="flex flex-wrap gap-2">
                  <Select value={newDim} onValueChange={setNewDim}>
                    <SelectTrigger aria-label="风险维度" className="w-[170px] h-8 text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="contract">需求契约与闭环</SelectItem>
                      <SelectItem value="state_machine">状态机与生命周期</SelectItem>
                      <SelectItem value="boundary_negative">边界值与逆向拒绝</SelectItem>
                      <SelectItem value="compatibility_blast">存量兼容与爆炸半径</SelectItem>
                      <SelectItem value="security_invariant">安全与权限红线</SelectItem>
                      <SelectItem value="resilience_concurrency">并发与异常韧性</SelectItem>
                      <SelectItem value="client_ux">真实客户端体验</SelectItem>
                    </SelectContent>
                  </Select>
                  <Select value={newPrio} onValueChange={(v) => setNewPrio(v as typeof newPrio)}>
                    <SelectTrigger aria-label="优先级" className="w-[80px] h-8 text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="P0">P0</SelectItem>
                      <SelectItem value="P1">P1</SelectItem>
                      <SelectItem value="P2">P2</SelectItem>
                    </SelectContent>
                  </Select>
                  <Input
                    aria-label="评测项标题"
                    value={newTitle}
                    onChange={(e) => setNewTitle(e.target.value)}
                    placeholder="评测项标题（如：阿语 RTL 下比分牌不反转）"
                    className="flex-1 min-w-[200px] h-8 text-xs"
                  />
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Input
                    aria-label="客观预期"
                    value={newOracle}
                    onChange={(e) => setNewOracle(e.target.value)}
                    placeholder="预期结果，如页面无水平溢出、无破图"
                    className="flex-1 min-w-[240px] h-8 text-xs"
                  />
                  {!manualOnly && (
                    <Input aria-label="自动检查条件" value={newChecks} onChange={(e) => setNewChecks(e.target.value)}
                      placeholder="检查条件，用逗号分隔，如 horizontal_overflow == false, broken_images == 0"
                      className="flex-1 min-w-[240px] h-8 text-xs" />
                  )}
                  <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
                    <input type="checkbox" checked={manualOnly} onChange={(e) => setManualOnly(e.target.checked)} />
                    仅人工执行
                  </label>
                  <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
                    <input type="checkbox" checked={newProposeKb} onChange={(e) => setNewProposeKb(e.target.checked)} />
                    同步生成 KB 规则草案
                  </label>
                  <Button type="button" size="sm" onClick={() => void handleAddHumanItem()}>添加</Button>
                  <Button type="button" size="sm" variant="ghost" onClick={() => setShowAddForm(false)}>取消</Button>
                </div>
              </div>
            )}

            {/* 7-Dimension Items List */}
            <div className="space-y-2">
              {activeItems.map((it) => (
                <div key={it.id} className="rounded-md border p-2.5 text-xs space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="outline" className="text-[10px]">{it.item_code}</Badge>
                      <Badge variant="secondary" className="text-[10px]">{it.dimension_label}</Badge>
                      <Badge variant={it.priority === 'P0' ? 'destructive' : 'outline'} className="text-[10px]">
                        {it.priority}{it.is_hard_gate ? ' · 红线' : ''}
                      </Badge>
                      <span className="font-semibold">{it.title}</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Badge variant={it.execution_outcome === 'PASS' ? 'default' : it.execution_outcome === 'FAIL' ? 'destructive' : 'outline'} className="text-[10px]">
                        {it.execution_outcome}
                      </Badge>
                      {editablePlan && !active.source_refs?.strategy?.risks.some(r => r.item_code === it.item_code) && (
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-6 px-2 text-[11px]"
                          onClick={() => void handleDeleteItem(it, true)}
                        >
                          移除并废止旧知识
                        </Button>
                      )}
                      {canExecute && editablePlan && it.execution_mode !== 'manual_only' && (
                        <Button type="button" size="sm" variant="outline" onClick={() => {
                          void updateEvalItem(active.id, it.id, { execution_mode: 'manual_only', review_note: '审核转为人工核验' })
                            .then(setActive).catch(() => toast.error('转人工失败，请刷新后重试'))
                        }}>转人工核验</Button>
                      )}
                      {canExecute && it.execution_outcome === 'FAIL' && (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          className="h-6 px-2 text-[11px]"
                          onClick={() => {
                            setWaiveType(it.is_hard_gate || it.priority === 'P0' ? 'update_spec' : 'risk_waive')
                            setWaiveReason('')
                            setWaiveApprover('')
                            setWaiveTarget(it)
                          }}
                        >
                          {it.is_hard_gate || it.priority === 'P0' ? '申请改口径' : '豁免 / 改口径'}
                        </Button>
                      )}
                    </div>
                  </div>
                  <div className="text-[11px] text-muted-foreground">
                    {it.execution_mode === 'manual_only' && <Badge variant="outline">人工执行</Badge>}
                    预期 Oracle：{it.oracle?.expected || '-'} · 目标端：{it.target_clients.join(', ')}
                  </div>
                  {it.source_trace?.care_id != null && <p>{it.preconditions} · {String(it.executable_spec?.instruction ?? '')}</p>}
                  {!!it.oracle?.checks?.length && <p className="break-words">验收检查 · {it.oracle.checks.join('、')}</p>}
                  {it.source_trace?.care_id != null && active.source_refs?.care?.readiness?.[String(it.source_trace.care_id)] && (
                    <p className="break-words">执行条件 · {active.source_refs.care.readiness[String(it.source_trace.care_id)].requires}</p>
                  )}
                  <ExecutionEvidence item={it}
                    editable={canExecute && ['running', 'completed'].includes(active.status)}
                    onReviewed={updated => {
                      setActive(current => current?.id === updated.id ? updated : current)
                      setHistory(rows => rows.map(row => row.id === updated.id ? { ...row, ...updated } : row))
                      setWaiveTarget(null)
                    }}
                  />
                  {it.execution_mode === 'manual_only' && (
                    <ManualResult
                      item={it}
                      editable={canExecute && ['running', 'completed'].includes(active.status)
                        && it.execution_outcome !== 'WAIVED_FAIL'}
                      onSaved={(updated) => {
                        setActive((current) => current?.id === updated.id ? updated : current)
                        setHistory((rows) => rows.map((row) => row.id === updated.id ? { ...row, ...updated } : row))
                        setWaiveTarget(null)
                      }}
                    />
                  )}
                </div>
              ))}
            </div>

            {/* Inline Waiver / Update Spec Box */}
            {waiveTarget && waiveTarget.eval_set_id === active.id && (
              <div className="rounded-md border border-primary p-3 space-y-2 bg-muted/20 text-xs">
                <div className="font-semibold">
                  处理未通过项 {waiveTarget.item_code}（{waiveTarget.priority}）：{waiveTarget.title}
                </div>
                <div className="flex flex-wrap gap-2">
                  <Select value={waiveType} onValueChange={(v) => setWaiveType(v as typeof waiveType)}>
                    <SelectTrigger aria-label="豁免类型" className="w-[190px] h-8 text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {!waiveTarget.is_hard_gate && waiveTarget.priority !== 'P0' && (
                        <SelectItem value="risk_waive">业务接受 · 风险豁免 (WAIVED_FAIL)</SelectItem>
                      )}
                      <SelectItem value="update_spec">需求改口径 · 更新知识库</SelectItem>
                    </SelectContent>
                  </Select>
                  {waiveType === 'update_spec' && <p>变更仅生成待审草案。获批后需按新口径复测，原失败结论保留。</p>}
                  {waiveType === 'risk_waive' && <Input
                    aria-label="确认人"
                    value={waiveApprover}
                    onChange={(e) => setWaiveApprover(e.target.value)}
                    placeholder="业务/研发确认人（P1 必填）"
                    className="w-[180px] h-8 text-xs"
                  />}
                  <Input
                    aria-label="豁免理由或新口径"
                    value={waiveReason}
                    onChange={(e) => setWaiveReason(e.target.value)}
                    placeholder="填写业务可接受理由或新口径说明..."
                    className="flex-1 min-w-[200px] h-8 text-xs"
                  />
                  {waiveType === 'risk_waive' && (
                    <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
                      <input type="checkbox" checked={waiveAutoDefect} onChange={(e) => setWaiveAutoDefect(e.target.checked)} />
                      自动生成缺陷债
                    </label>
                  )}
                  <Button type="button" size="sm" onClick={() => void handleSubmitWaiver()}>确认提交</Button>
                  <Button type="button" size="sm" variant="ghost" onClick={() => setWaiveTarget(null)}>取消</Button>
                </div>
              </div>
            )}

            {/* Ambiguities + Exclusions + Cross-Version KB Patches */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 text-xs">
              <div className="rounded-md border p-3 space-y-1.5">
                <div className="font-semibold">需求歧义清单 & 显式裁剪声明</div>
                {active.ambiguities.map((a, i) => (
                  <div key={i} className="text-[11px] text-muted-foreground">[歧义] {a}</div>
                ))}
                {active.exclusions.map((e, i) => (
                  <div key={i} className="text-[11px] text-muted-foreground">[裁剪] {e.label ?? e.dimension} · {e.reason}</div>
                ))}
              </div>

              <div className="rounded-md border p-3 space-y-2">
                <div className="font-semibold">跨版本知识库变更草案（KB Patches: {active.knowledge_patches.length}）</div>
                {active.knowledge_patches.length === 0 ? (
                  <div className="text-[11px] text-muted-foreground">暂无待确认的知识库变更草案</div>
                ) : (
                  active.knowledge_patches.map((p) => (
                    <div key={p.id} className="rounded border p-2 space-y-1 bg-muted/10">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium truncate">[{p.operation}] {p.proposed_title}</span>
                        <Badge variant="outline" className="text-[10px]">{p.status}</Badge>
                      </div>
                      <div className="text-[11px] text-muted-foreground">{p.reason}</div>
                      {p.status === 'pending' && (
                        <div className="flex gap-1.5 pt-1">
                          <Button type="button" size="sm" className="h-6 px-2 text-[11px]" onClick={() => void handlePatchDecision(p.id, 'apply')}>
                            应用到知识库
                          </Button>
                          <Button type="button" size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => void handlePatchDecision(p.id, 'reject')}>
                            拒绝
                          </Button>
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

const channelNames: Record<string, string> = { api: 'API', desktop_chromium: 'Web', android_real_chrome: 'Android', ios_real_safari: 'iOS' }
const percent = (value?: number | null) => value == null ? '未测' : value + '%'

const gapLabels: Record<string, string> = {
  BLOCKED_ENV: '环境阻塞', BLOCKED_RESOURCE: '资源不足', BLOCKED_PERMISSION: '未获授权',
  CAPABILITY_GAP: 'Agent 能力不足', NEEDS_REVIEW: '待人工确认',
}

function Coverage({ detail }: { detail: EvalSetDetail }) {
  const coverage = detail.release_breakdown.coverage
  if (!coverage) return null
  const items = detail.items.filter(i => i.review_action !== 'deleted' && i.execution_mode !== 'manual_only')
  const clients = [...new Set(items.flatMap(i => i.target_clients))]
  return (
    <div className="space-y-2 text-xs">
      <p>目标覆盖 {percent(coverage.target_percent)} · 有效证据 {coverage.verified}/{coverage.required}（{percent(coverage.evidence_percent)}） · 已测通过率 {percent(coverage.tested_pass_percent)} · 未解决 {coverage.unresolved} 项</p>
      {coverage.p0 && <p>P0 证据完整 {coverage.p0.verified}/{coverage.p0.required} 个目标 · 失败 {coverage.p0.failed_items} 项</p>}
      {coverage.gaps && <p>{Object.entries(coverage.gaps).map(([k, n]) => (gapLabels[k] ?? k) + ' ' + n).join(' · ')}</p>}
      {coverage.automatic_verified != null && <p>自动实测 {coverage.automatic_verified} · 人工记录 {coverage.human_verified}</p>}
      <p className="text-muted-foreground">未测维度不计分。人工项单独记录，业务判断和浏览器会话异常共同影响放行。</p>
      {detail.release_breakdown.dimensions && <p>
        {Object.entries(detail.release_breakdown.dimensions).map(([key, value]) => (
          <span className="mr-3" key={key}>
            {({ functional_correctness: '功能', mobile_ux_compatibility: '体验', regression_stability: '回归', evidence_completeness: '证据' } as Record<string, string>)[key] ?? key}
            {value.score == null ? ' 未测' : ' ' + value.score + '/' + value.max}
          </span>
        ))}
      </p>}
      {!!clients.length && <div className="overflow-x-auto">
        <table className="w-full text-left">
          <caption className="text-left font-medium">业务核验矩阵</caption>
          <thead><tr><th scope="col" className="py-2">验收规则</th>{clients.map(c => <th scope="col" key={c}>{channelNames[c] ?? c}</th>)}</tr></thead>
          <tbody>{items.map(item => (
            <tr key={item.id} className="border-t">
              <th scope="row" className="min-w-32 py-2 font-normal">{item.title}</th>
              {clients.map(client => {
                const row = item.execution_summary?.records?.find(r => r.client === client)
                const status = row?.business_outcome ?? row?.outcome
                return <td className="px-1" key={client}>
                  {!item.target_clients.includes(client) ? '不适用' : !row ? '未取证' : (
                    <a className={status === 'FAIL' ? 'text-destructive underline' : 'underline'} href={'#eval-' + item.id + '-' + client}>
                      {status}
                    </a>
                  )}
                </td>
              })}
            </tr>
          ))}</tbody>
        </table>
        {clients.map(c => {
          const session = items.flatMap(i => i.execution_summary?.records ?? []).find(r => r.client === c && r.session_outcome)
          return session && <span className="mr-3" key={c}>{channelNames[c] ?? c} 会话 {session.session_outcome}</span>
        })}
      </div>}
    </div>
  )
}

async function downloadShot(setId: number, digest: string) {
  try {
    const blob = await getEvalScreenshot(setId, digest)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = digest + '.png'
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  } catch {
    toast.error('评测截图下载失败，请核对权限与文件完整性')
  }
}

const shotLabels: Record<string, string> = { initial: '首屏', switched: '切换后', returned: '切回后' }

function ExecutionEvidence({ item, editable, onReviewed }: {
  item: EvalItemRecord; editable: boolean; onReviewed: (updated: EvalSetDetail) => void
}) {
  const { records = [], history = [] } = item.execution_summary ?? {}
  return (
    <div className="space-y-1 break-words">
      {records.map((row, index) => (
        <details id={'eval-' + item.id + '-' + row.client} key={index} className="rounded border px-2 py-1">
          <summary className="cursor-pointer">
            {row.client} · {row.outcome ?? '待核验'} {row.gap && (gapLabels[row.gap] ?? row.gap)} {row.reason} {row.run_id && ' · Run ' + row.run_id}
          </summary>
          {item.source_trace?.care_id === 'RBA-08' ? (
            <LogoutEvidence device={row.device} failed={row.outcome === 'FAIL'} />
          ) : row.device && (
            <div className="my-2 space-y-1.5 text-xs">
              {['MC-08', 'INB-07', 'HOST-03', 'MEM-07'].includes(String(item.source_trace?.care_id)) &&
                <SwitchEvidence device={row.device} />}
              {row.business_outcome && <p>业务 {row.business_outcome} {row.session_outcome && ' · 会话 ' + row.session_outcome}</p>}
              {row.device.attempted != null && <p>输入 {row.device.attempted} 字 · 保留 {row.device.retained} 字 · {row.device.warning ? '已提示' : '未观察到超限提示'}</p>}
              {row.device.translation && (
                <div className="space-y-1 rounded bg-muted/40 p-2">
                  <p>{row.device.translation.member ? '会员手选' : '访客自动识别'} · 目标 {row.device.translation.language} · 识别结果 {row.device.translation.targets.join('、') || '未确认'}</p>
                  <p>来信中译 · <bdi>{row.device.translation.incoming}</bdi></p>
                  <p>回复预览 · <bdi>{row.device.translation.preview}</bdi></p>
                  <p>实收匹配 {row.device.translation.delivered ?? '未取证'} · 刷新后匹配 {row.device.translation.reloaded ?? '未取证'}</p>
                </div>
              )}
              {row.device.observations && <details>
                <summary>查看本轮采集值与比对条件</summary>
                {Object.entries(row.device.observations).map(([name, event]) =>
                  <p key={name}>{name} · <code>{JSON.stringify(event)}</code></p>)}
              </details>}
              {row.assertions?.some(a => a.check === '语义复核') &&
                <LanguageEvidence key={row.proof} item={item} row={row} editable={editable} onReviewed={onReviewed} />}
              {row.device.requests?.map((r, n) => <p className="break-all" key={n}>{r.path} · {r.node} · {r.query_sport} · HTTP {r.status ?? '未取证'} · SHA-256 {r.sha256 ?? '缺失'}</p>)}
              {!row.device.requests && <p>{row.device.model} · 宽度 {row.device.width ?? '未知'} px · 可见区待加载图片 {row.device.pending_images ?? '未知'} · 已取消请求 {row.device.cancelled ?? '未知'}</p>}
              {row.diagnosis && <p>诊断 · {row.diagnosis.category} · {row.diagnosis.reason}</p>}
              {row.diagnosis?.draft && <details><summary>缺陷草稿 · {row.diagnosis.draft.title}</summary>
                {row.diagnosis.draft.steps.map((s,i) => <p key={i}>{s}</p>)}
              </details>}
              {!!row.device.pending_hosts?.length && <p>待加载图片域名 · {row.device.pending_hosts.join('、')}</p>}
              {Object.entries(row.device.screenshots ?? {}).map(([phase, digest]) => (
                <Button key={phase} type="button" size="sm" variant="outline" onClick={() => void downloadShot(item.eval_set_id, digest)}>
                  下载{shotLabels[phase]}截图
                </Button>
              ))}
              {row.device.match_links != null && <p>本球类赛事链接 {row.device.match_links} 条</p>}
              {!!row.device.errors?.length && <p>控制台错误 · {row.device.errors.join('、')}</p>}
              {row.device.resources?.map((r, i) => <p key={i}>{r.type} · {r.status ?? r.reason} · {r.url}</p>)}
              {row.device.reference_error && <p>公开列表对照不可用 · {row.device.reference_error}</p>}
              {row.device.news?.map((phase) => (
                <details key={phase.phase} className="rounded bg-muted/40 px-2 py-1">
                  <summary className="cursor-pointer">
                    {({ initial: '首次进入足球', switched: '切换篮球', returned: '切回足球' })[phase.phase]}
                    {' · '}{phase.status} · {phase.ids.length} 条
                    {phase.aggregate_match && ' · 与聚合列表同序'}
                  </summary>
                  {!!phase.mixed.length && <p className="break-all text-destructive">跨球类稿件 · {phase.mixed.join('、')}</p>}
                  {!!phase.placeholders.length && <p className="break-all text-destructive">占位标题 · {phase.placeholders.join('、')}</p>}
                  {!!phase.shared_placeholders?.length && <p>接口已含占位标题，请复核运营配置 · {phase.shared_placeholders.join('、')}</p>}
                  {!!phase.title_mismatches?.length && <p>同一稿件标题与接口不一致 · {phase.title_mismatches.join('、')}</p>}
                  <p className="break-all">页面 ID · {phase.ids.join('、') || '缺少证据'}</p>
                  <p className="break-all">接口 ID · {phase.expected_ids.join('、') || '缺少证据'}</p>
                </details>
              ))}
            </div>
          )}
          {row.assertions?.map((check, i) => (
            <p key={i} className="mt-1">
              {check.phase && shotLabels[check.phase] + ' · '}{check.status} · {check.check} · 预期 {String(check.expected)} · 实测 {check.actual == null ? '缺少证据' : String(check.actual)}
            </p>
          ))}
        </details>
      ))}
      {!!history.length && (
        <details>
          <summary className="cursor-pointer">人工核验历史（{history.length}）</summary>
          {history.map((entry, i) => (
            <p key={i}>{entry.recorded_at && new Date(entry.recorded_at).toLocaleString()} · {entry.user_id ? '用户 #' + entry.user_id : '旧记录'} · {entry.client && (channelNames[entry.client] ?? entry.client) + ' · '}{entry.outcome} · {entry.note}</p>
          ))}
        </details>
      )}
    </div>
  )
}

function ManualResult({ item, editable, onSaved }: {
  item: EvalItemRecord
  editable: boolean
  onSaved: (updated: EvalSetDetail) => void
}) {
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [outcome, setOutcome] = useState<ManualOutcome | null>(null)
  const [note, setNote] = useState('')
  const [channel, setChannel] = useState('')
  const [build, setBuild] = useState('')
  const [role, setRole] = useState('')
  const [environment, setEnvironment] = useState('test5')
  const [file, setFile] = useState<File>()
  const incomplete = outcome === 'PASS' && (!build.trim() || !role.trim() || !file || note.trim().length < 5)
  const multi = item.target_clients.length > 1
  const savedNote = item.execution_summary?.note

  const save = async () => {
    if (!outcome || !note.trim() || saving) return
    setSaving(true)
    try {
      let proof
      if (outcome === 'PASS' && file) {
        if (file.size > 3 * 1024 * 1024) throw new Error('PNG 截图不能超过 3 MiB')
        const png = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader()
          reader.onload = () => resolve(String(reader.result).split(',')[1])
          reader.onerror = () => reject(new Error('截图读取失败'))
          reader.readAsDataURL(file)
        })
        proof = { build, role, environment, evidence_png: png }
      }
      const detail = await recordManualOutcome(item.eval_set_id, item.id, outcome, note.trim(), multi ? channel : undefined, proof)
      setFile(undefined)
      setChannel('')
      setNote('')
      setOutcome(null)
      onSaved(detail)
      setOpen(false)
      toast.success(`已保存人工结果，放行结论为 ${detail.release_verdict}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存人工结果失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-2">
      {typeof savedNote === 'string' && savedNote && <p className="break-words">实测记录：{savedNote}</p>}
      {editable && (open ? (
        <div className="flex flex-wrap gap-2 items-center">
          {multi && <Select value={channel} onValueChange={setChannel} disabled={saving}>
            <SelectTrigger aria-label="实测目标端" className="w-40"><SelectValue placeholder="选择实测目标端" /></SelectTrigger>
            <SelectContent>{item.target_clients.map(c => <SelectItem value={c} key={c}>{channelNames[c] ?? c}</SelectItem>)}</SelectContent>
          </Select>}
          <div role="group" aria-label="人工执行结果" className="flex flex-wrap gap-1">
            {([['PASS', '通过'], ['FAIL', '失败'], ['BLOCKED', '阻塞']] as const)
              .map(([value, label]) => (
                <Button key={value} type="button" size="sm" disabled={saving} aria-pressed={outcome === value}
                  variant={outcome === value ? 'default' : 'outline'} onClick={() => setOutcome(value)}>
                  {label}
                </Button>
              ))}
          </div>
          {outcome === 'PASS' && <>
            <Input aria-label="实际构建号" placeholder="实际构建号" value={build} onChange={e => setBuild(e.target.value)} />
            <Input aria-label="实测角色" placeholder="实测角色" value={role} onChange={e => setRole(e.target.value)} />
            <Input aria-label="实测环境" placeholder="test 或 test5" value={environment} onChange={e => setEnvironment(e.target.value)} />
            <label>独立脱敏截图（PNG，最多 3 MiB）<Input type="file" accept="image/png" onChange={e => setFile(e.target.files?.[0])} /></label>
            <p>请填写具体实测值。红线失败后请新建复测草稿。截图仅证明本次人工提交，仍需核对内容。</p>
          </>}
          <Input aria-label="实测记录" required placeholder="实际表现或证据链接（必填）" disabled={saving}
            className="min-w-[160px] flex-1" maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
          <Button type="button" size="sm" disabled={!outcome || incomplete || !note.trim() || saving || (multi && !channel)} onClick={() => void save()}>
            {saving ? '保存中…' : '保存结果'}
          </Button>
          <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={() => setOpen(false)}>取消</Button>
        </div>
      ) : (
        <Button type="button" size="sm" variant="outline" onClick={() => {
          setOutcome(null)
          setNote('')
          setOpen(true)
        }}>回填人工结果</Button>
      ))}
    </div>
  )
}
