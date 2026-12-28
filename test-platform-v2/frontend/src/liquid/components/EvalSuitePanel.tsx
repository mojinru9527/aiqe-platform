import { useProjectActions } from '../projectAccess'
import { useEffect, useRef, useState } from 'react'
import { useOpenCreatedRun } from '../useOpenCreatedRun'
import { FileUp, GitCompare, Radar, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import {
  analyzeChangeImpact, diffEvalRevision, executeEvalRevision, generateEvalRevision,
  manualVerifyEvalCase, reviewEvalRevision, updateEvalRevision,
  type EvalCaseRow,
  type EvalSuiteRevisionData,
} from '../api'
import { createUnifiedRun } from '../apiRuns'
import { ClarificationBar } from './ClarificationBar'
import { EvalCaseRowItem } from './EvalCaseRowItem'
import { EvalSuiteReviewBar } from './EvalSuiteReviewBar'
import { PlaybookPickerBar } from './PlaybookPickerBar'
import { useEvalSuiteDepth } from './useEvalSuiteDepth'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

interface Props {
  versionId: string
  versionCode: string
  revision: EvalSuiteRevisionData | null
  onRevisionChange: (rev: EvalSuiteRevisionData, scope?: Record<string, unknown>) => void
  onExecuted?: (sessionId: string) => void
}

export function EvalSuitePanel({ versionId, versionCode, revision, onRevisionChange, onExecuted }: Props) {
  const { execute } = useProjectActions()
  const openCreatedRun = useOpenCreatedRun()
  const { activePackSlug, activeEnvName } = useLiquidStore()
  const [reqText, setReqText] = useState('')
  const [changedFiles, setChangedFiles] = useState('')
  const [execMode, setExecMode] = useState<'incremental' | 'full'>('incremental')
  const [dimensionFilter, setDimensionFilter] = useState<string>('all')
  const [loading, setLoading] = useState(false)
  const [executing, setExecuting] = useState(false)
  const [savingCase, setSavingCase] = useState(false)
  const [scopeSummary, setScopeSummary] = useState<Record<string, unknown> | null>(null)
  const [impactSummary, setImpactSummary] = useState<string>('')
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const { playbooks, selectedPbs, togglePlaybook, applyRecommended, sourceDocSummary, handleImportDocFile } =
    useEvalSuiteDepth(activePackSlug, reqText, (lines) => setReqText(lines))

  useEffect(() => {
    const pts = revision?.requirement_points || []
    if (pts.length > 0) setReqText(pts.map((p, idx) => `${idx + 1}. ${p.text}`).join('\n'))
    else if (!revision) setReqText('')
  }, [revision, versionId])

  const parsedFiles = () => changedFiles.split('\n').map((s) => s.trim()).filter(Boolean)

  const handleGenerate = async () => {
    if (!reqText.trim() && !changedFiles.trim()) { toast.error('请输入本版本需求条目（或 PR 变更文件列表）'); return }
    setLoading(true)
    try {
      const rev = await generateEvalRevision({
        pack_slug: activePackSlug,
        version_code: versionCode || 'v1.0.0',
        version_id: versionId || undefined,
        requirements: reqText,
        changed_files: parsedFiles(),
        selected_playbooks: selectedPbs,
        source_doc_summary: sourceDocSummary,
      })
      setScopeSummary(null)
      onRevisionChange(rev)
      toast.success(`已生成 Rev ${rev.revision} 评测集（${rev.cases.length} 条用例，覆盖率 ${Math.round(rev.coverage.coverage_rate * 100)}%）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '生成评测集失败')
    } finally { setLoading(false) }
  }

  const handleIncrementalDiff = async () => {
    if (!revision) return
    setLoading(true)
    try {
      const res = await diffEvalRevision({
        previous_revision: revision,
        new_requirements: reqText,
        changed_files: parsedFiles(),
        execution_mode: execMode,
        source_doc_summary: sourceDocSummary,
        version_id: versionId || undefined,
      })
      setScopeSummary(res.execution_scope)
      onRevisionChange(res.revision, res.execution_scope)
      toast.success(`已完成 Rev ${revision.revision} -> Rev ${res.revision.revision} 三路增量 Diff`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '计算增量 Diff 失败')
    } finally { setLoading(false) }
  }

  const handleFreezeReview = async () => {
    if (!revision?.revision_id) return
    setLoading(true)
    try {
      const frozen = await reviewEvalRevision(revision.revision_id, { note: '资深测试基线评审通过，准予执行与验收' })
      onRevisionChange(frozen)
      toast.success(`评测集 Rev ${frozen.revision} 已评审通过并冻结基线`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '冻结评测基线失败')
    } finally { setLoading(false) }
  }

  const handleExecuteSuite = async (singleCaseId?: string) => {
    if (!revision?.revision_id) return
    setExecuting(true)
    try {
      const res = await executeEvalRevision(revision.revision_id, {
        mode: execMode,
        ...(singleCaseId ? { case_ids: [singleCaseId] } : {}),
        environment: activeEnvName || 'test',
        version_id: versionId || undefined,
      })
      onRevisionChange(res.revision)
      onExecuted?.(res.session_id)
      const r = res.round_summary
      const reuseNote = (r.reused_pass_count ?? 0) > 0 ? `（复用上次通过 ${r.reused_pass_count} 条）` : ''
      toast.success(`第 ${r.round_no} 轮完成：实跑 ${r.executed_count} 条${reuseNote} · 通过 ${r.passed} · 待实测 ${r.needs_verify ?? 0} · 待联调 ${r.pending_backend} · 失败 ${r.failed}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '执行评测集失败')
    } finally { setExecuting(false) }
  }

  const handleAnalyzeImpact = async () => {
    setLoading(true)
    try {
      const res = await analyzeChangeImpact({ pack_slug: activePackSlug, changed_files: parsedFiles(), change_summary: reqText.slice(0, 300), environment: activeEnvName || 'test' })
      const suiteLen = (Array.isArray(res.recommended_suites) ? res.recommended_suites.length : 0) + (Array.isArray(res.recommended_scenarios) ? res.recommended_scenarios.length : 0)
      const targets = Array.isArray(res.recommended_targets) ? res.recommended_targets.length : suiteLen
      const risk = String(res.change_risk_tier || res.overall_risk || res.risk_level || 'L0')
      if (targets === 0 && parsedFiles().length > 0) {
        setImpactSummary('未绑定代码仓索引（命中 0 项 · 以需求与对抗模式库为准）')
        toast.info('当前动态配置包尚未绑定代码仓文件索引，影响面以需求评测集与 8 大对抗模式库为准')
      } else {
        setImpactSummary(`受影响目标 ${targets} 项 · 风险 ${risk}`)
        toast.success(`变更影响分析完成：命中 ${targets} 个推荐回归目标`)
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '变更影响分析失败')
    } finally { setLoading(false) }
  }

  const handleSaveCase = async (updatedCase: EvalCaseRow) => {
    if (!revision?.revision_id) return
    setSavingCase(true)
    try {
      const saved = await updateEvalRevision(revision.revision_id, { cases: revision.cases.map((c) => (c.case_id === updatedCase.case_id ? updatedCase : c)) })
      onRevisionChange(saved)
      toast.success(`用例 ${updatedCase.case_id} 修改已持久化入库`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存用例修改失败')
    } finally { setSavingCase(false) }
  }

  const handleManualVerify = async (caseId: string, status: 'MANUAL_PASS' | 'MANUAL_FAIL' | 'PENDING_BACKEND', note: string) => {
    if (!revision?.revision_id) return
    setSavingCase(true)
    try {
      const res = await manualVerifyEvalCase(revision.revision_id, caseId, { status, evidence_note: note })
      onRevisionChange(res.revision)
      toast.success(`用例 ${caseId} 人工复核已记录：${status}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '提交人工复核失败')
    } finally { setSavingCase(false) }
  }

  const handleDispatchAgent = (cid: string) => {
    if (!revision?.revision_id) return
    void createUnifiedRun({ pack_slug: activePackSlug, revision_id: revision.revision_id, case_ids: [cid], environment: activeEnvName || 'test', version_id: versionId || undefined })
      .then((run) => openCreatedRun(run.run_id))
      .catch((err: Error) => toast.error(err.message || '派发 Agent 实测失败'))
  }

  const dimensions = revision ? ['all', ...Array.from(new Set(revision.cases.map((c) => c.dimension)))] : ['all']
  const visibleCases = revision ? revision.cases.filter((c) => dimensionFilter === 'all' || c.dimension === dimensionFilter) : []

  return (
    <GlassPanel className="space-y-4 p-5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
          <h2 className="text-sm font-bold">结构化需求评测集审阅 · 评审冻结 & 一键执行回写</h2>
        </div>
        {revision && (
          <div className="flex flex-wrap items-center gap-1.5">
            <GlassBadge tone="accent">Rev {revision.revision}</GlassBadge>
            <span title={revision.degraded_reason || revision.model_used || ''}><GlassBadge tone={revision.generation_mode === 'LLM_FIRST' ? 'success' : 'warning'}>{revision.generation_mode === 'LLM_FIRST' ? `LLM (${revision.model_used || '已启用'})` : '规则降级'}</GlassBadge></span>
            <GlassBadge tone={revision.review_status === 'REVIEWED_FROZEN' ? 'success' : 'warning'}>{revision.review_status === 'REVIEWED_FROZEN' ? `已冻结 (${revision.reviewed_by || 'QA'})` : '待评审 (DRAFT)'}</GlassBadge>
            <GlassBadge tone="success">对齐 {revision.coverage.covered_points}/{revision.coverage.total_points} ({Math.round(revision.coverage.coverage_rate * 100)}%)</GlassBadge>
          </div>
        )}
      </div>

      {execute && <><div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        <label className="block space-y-1">
          <div className="flex items-center justify-between gap-2">
            <span className="font-medium">本版本需求条目（支持直接导入 PRD / OpenAPI 文档）</span>
            <input ref={fileInputRef} type="file" accept=".md,.txt,.yaml,.yml,.json" className="hidden" onChange={(e) => void handleImportDocFile(e)} />
            <GlassButton size="sm" className="shrink-0 whitespace-nowrap" onClick={() => fileInputRef.current?.click()}><FileUp className="size-3.5" aria-hidden="true" /><span>导入文档</span></GlassButton>
          </div>
          <textarea aria-label="需求条目" rows={3} placeholder="1. VIP 权益页正常展示；&#10;2. 支付接口 /pay 禁止自动扣费；&#10;3. 运营后台 VIP 配置（开发中）" value={reqText} onChange={(e) => setReqText(e.target.value)} className="glass-sub w-full rounded-2xl px-3 py-2 focus:outline-none" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">PR 变更文件列表（每行一个路径，可选）</span>
          <textarea aria-label="变更文件" rows={3} placeholder="src/pages/vip/Benefits.tsx&#10;src/api/vip.py" value={changedFiles} onChange={(e) => setChangedFiles(e.target.value)} className="glass-sub w-full rounded-2xl px-3 py-2 font-mono focus:outline-none" />
        </label>
      </div>

      <PlaybookPickerBar playbooks={playbooks} selectedIds={selectedPbs} onToggle={togglePlaybook} onApplyRecommended={applyRecommended} />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="回归范围模式" value={execMode} onChange={(e) => setExecMode(e.target.value as 'incremental' | 'full')} className="glass-pill rounded-full px-3 py-1.5 text-xs font-medium">
            <option value="incremental">仅跑变更/新增/未通过（增量回归）</option>
            <option value="full">全量回归（排除已废弃）</option>
          </select>
          {scopeSummary && <GlassBadge tone="accent">待执行 {String(scopeSummary.selected_count ?? 0)} 条</GlassBadge>}
          {impactSummary && <GlassBadge tone="warning">{impactSummary}</GlassBadge>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <GlassButton size="sm" disabled={loading} onClick={() => void handleAnalyzeImpact()}><Radar className="size-3.5" aria-hidden="true" /><span>变更影响分析</span></GlassButton>
          {revision && <GlassButton size="sm" disabled={loading} onClick={() => void handleIncrementalDiff()}><GitCompare className="size-3.5" aria-hidden="true" /><span>生成 Rev {revision.revision + 1} 增量 Diff</span></GlassButton>}
          <GlassButton variant="primary" size="sm" disabled={loading} onClick={() => void handleGenerate()}><Sparkles className="size-3.5" aria-hidden="true" /><span>{loading ? '生成中…' : '生成结构化评测集'}</span></GlassButton>
        </div>
      </div></>}

      {revision && revision.generation_mode !== 'LLM_FIRST' && revision.degraded_reason && (
        <div className="rounded-xl px-3 py-2 text-xs" style={{ background: 'var(--lg-surface-subtle)', color: 'var(--lg-warning)' }}>
          评测生成降级提示：{revision.degraded_reason}
        </div>
      )}
      {revision && (
        <div className="space-y-2.5">
          <ClarificationBar questions={revision.clarification_questions || []} packRulesApplied={revision.pack_rules_applied || []} sourceDocSummary={revision.source_doc_summary} />
          <EvalSuiteReviewBar revision={revision} execMode={execMode} loading={loading} executing={executing} dimensions={dimensions} dimensionFilter={dimensionFilter} onDimensionChange={setDimensionFilter} onFreezeReview={() => void handleFreezeReview()} onExecuteSuite={() => void handleExecuteSuite()} />
          <div className="max-h-96 space-y-2 overflow-y-auto pr-1">
            {visibleCases.map((item) => (
              <EvalCaseRowItem key={item.case_id} item={item} canEdit={execute && revision.review_status !== 'REVIEWED_FROZEN'} saving={savingCase || executing} onSaveCase={handleSaveCase} onRerunCase={execute ? handleExecuteSuite : undefined} onManualVerify={execute ? handleManualVerify : undefined} onDispatchAgent={execute && revision.revision_id ? handleDispatchAgent : undefined} />
            ))}
          </div>
        </div>
      )}
    </GlassPanel>
  )
}
