import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { GitCompare, ShieldCheck, Sparkles } from 'lucide-react'
import { toast } from 'sonner'
import {
  diffEvalRevision,
  generateEvalRevision,
  listAdversarialPlaybooks,
  type EvalSuiteRevisionData,
} from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

interface Props {
  versionCode: string
  revision: EvalSuiteRevisionData | null
  onRevisionChange: (rev: EvalSuiteRevisionData, scope?: Record<string, unknown>) => void
}

const DIFF_TONE: Record<string, 'neutral' | 'warning' | 'accent' | 'danger'> = {
  UNCHANGED: 'neutral',
  MODIFIED: 'warning',
  ADDED: 'accent',
  DEPRECATED: 'danger',
}

export function EvalSuitePanel({ versionCode, revision, onRevisionChange }: Props) {
  const { activePackSlug } = useLiquidStore()
  const [reqText, setReqText] = useState(
    '1. 核心用户登录后消息列表加载成功；\n2. 关键配置保存返回 ETag 防止并发静默覆盖；\n3. 阿拉伯语 RTL 320px 窄屏零水平溢出',
  )
  const [changedFiles, setChangedFiles] = useState('src/pages/support/ChatPane.tsx\nsrc/api/config.py')
  const [selectedPbs, setSelectedPbs] = useState<string[]>([
    'security_baseline',
    'concurrency_consistency',
    'session_isolation_resilience',
  ])
  const [execMode, setExecMode] = useState<'incremental' | 'full'>('incremental')
  const [dimensionFilter, setDimensionFilter] = useState<string>('all')
  const [loading, setLoading] = useState(false)
  const [scopeSummary, setScopeSummary] = useState<Record<string, unknown> | null>(null)

  const { data: playbooksRes } = useQuery({
    queryKey: ['liquid-playbooks', activePackSlug],
    queryFn: () => listAdversarialPlaybooks(),
    retry: false,
  })
  const playbooks = playbooksRes?.items || []

  const togglePlaybook = (id: string) => {
    setSelectedPbs((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const handleGenerate = async () => {
    setLoading(true)
    try {
      const files = changedFiles.split('\n').map((s) => s.trim()).filter(Boolean)
      const rev = await generateEvalRevision({
        pack_slug: activePackSlug,
        version_code: versionCode || 'v1.0.0',
        requirements: reqText,
        changed_files: files,
        selected_playbooks: selectedPbs,
      })
      setScopeSummary(null)
      onRevisionChange(rev)
      toast.success(`已生成 Rev ${rev.revision} 评测集（${rev.cases.length} 条用例，覆盖率 ${Math.round(rev.coverage.coverage_rate * 100)}%）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '生成评测集失败')
    } finally {
      setLoading(false)
    }
  }

  const handleIncrementalDiff = async () => {
    if (!revision) return
    setLoading(true)
    try {
      const files = changedFiles.split('\n').map((s) => s.trim()).filter(Boolean)
      const res = await diffEvalRevision({
        previous_revision: revision,
        new_requirements: reqText,
        changed_files: files,
        execution_mode: execMode,
      })
      setScopeSummary(res.execution_scope)
      onRevisionChange(res.revision, res.execution_scope)
      toast.success(`已完成 Rev ${revision.revision} -> Rev ${res.revision.revision} 三路增量 Diff`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '计算增量 Diff 失败')
    } finally {
      setLoading(false)
    }
  }

  const dimensions = revision ? ['all', ...Array.from(new Set(revision.cases.map((c) => c.dimension)))] : ['all']
  const visibleCases = revision ? revision.cases.filter((c) => dimensionFilter === 'all' || c.dimension === dimensionFilter) : []

  return (
    <GlassPanel className="space-y-4 p-5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
          <h2 className="text-sm font-bold">结构化需求评测集审阅 & Rev1 → Rev2 增量 Diff</h2>
        </div>
        {revision && (
          <div className="flex items-center gap-1.5">
            <GlassBadge tone="accent">Rev {revision.revision}</GlassBadge>
            <GlassBadge tone="success">
              需求覆盖 {revision.coverage.covered_points}/{revision.coverage.total_points} ({Math.round(revision.coverage.coverage_rate * 100)}%)
            </GlassBadge>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        <label className="block space-y-1">
          <span className="font-medium">本版本需求条目（支持修改后做 Rev1 → Rev2 增量 Diff）</span>
          <textarea aria-label="需求条目" rows={3} value={reqText} onChange={(e) => setReqText(e.target.value)} className="glass-sub w-full rounded-2xl px-3 py-2 focus:outline-none" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">PR 变更文件列表（每行一个路径）</span>
          <textarea aria-label="变更文件" rows={3} value={changedFiles} onChange={(e) => setChangedFiles(e.target.value)} className="glass-sub w-full rounded-2xl px-3 py-2 font-mono focus:outline-none" />
        </label>
      </div>

      <div className="space-y-1.5">
        <div className="flex items-center gap-1.5 font-medium lg-muted">
          <ShieldCheck className="size-3.5" aria-hidden="true" />
          <span>7 大资深测试对抗模式库（勾选即自动注入评测集）：</span>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {playbooks.map(({ playbook }) => {
            const checked = selectedPbs.includes(playbook.playbook_id)
            return (
              <button
                key={playbook.playbook_id}
                type="button"
                onClick={() => togglePlaybook(playbook.playbook_id)}
                className="rounded-full px-2.5 py-1 text-xs font-medium transition-colors"
                style={{
                  background: checked ? 'var(--lg-accent-soft)' : 'var(--lg-surface-subtle)',
                  color: checked ? 'var(--lg-accent)' : 'var(--lg-muted)',
                  border: '1px solid var(--lg-border-outer)',
                }}
              >
                {playbook.title.split('（')[0]}
              </button>
            )
          })}
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <select aria-label="回归范围模式" value={execMode} onChange={(e) => setExecMode(e.target.value as 'incremental' | 'full')} className="glass-pill rounded-full px-3 py-1.5 text-xs font-medium">
            <option value="incremental">仅跑变更与新增（增量回归）</option>
            <option value="full">全量回归（排除已废弃）</option>
          </select>
          {scopeSummary && <GlassBadge tone="accent">待执行 {String(scopeSummary.selected_count ?? 0)} 条</GlassBadge>}
        </div>
        <div className="flex items-center gap-2">
          {revision && (
            <GlassButton size="sm" disabled={loading} onClick={() => void handleIncrementalDiff()}>
              <GitCompare className="size-3.5" aria-hidden="true" />
              <span>生成 Rev {revision.revision + 1} 增量 Diff</span>
            </GlassButton>
          )}
          <GlassButton variant="primary" size="sm" disabled={loading} onClick={() => void handleGenerate()}>
            <Sparkles className="size-3.5" aria-hidden="true" />
            <span>{loading ? '生成中…' : '生成结构化评测集'}</span>
          </GlassButton>
        </div>
      </div>

      {revision && (
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-1">
              {dimensions.map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setDimensionFilter(d)}
                  className="rounded-full px-2.5 py-1 text-xs font-medium transition-colors"
                  style={{
                    background: dimensionFilter === d ? 'var(--lg-surface-strong)' : 'transparent',
                    color: dimensionFilter === d ? 'var(--lg-text)' : 'var(--lg-muted)',
                  }}
                >
                  {d === 'all' ? `全部 (${revision.cases.length})` : d}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(revision.diff_summary || {}).map(([k, v]) => (
                <GlassBadge key={k} tone={DIFF_TONE[k] || 'neutral'}>
                  {k}: {v}
                </GlassBadge>
              ))}
            </div>
          </div>

          <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
            {visibleCases.map((item) => (
              <div key={item.case_id} className="glass-sub space-y-1 rounded-2xl p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 font-semibold">
                    <span className="font-mono">{item.case_id}</span>
                    <span>{item.title}</span>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <GlassBadge tone={item.priority === 'P0' ? 'danger' : 'neutral'}>{item.priority}</GlassBadge>
                    <GlassBadge tone={DIFF_TONE[item.diff_status] || 'neutral'}>{item.diff_status}</GlassBadge>
                    <GlassBadge tone={item.status === 'PASS' ? 'success' : item.status === 'STALE_NEED_RETEST' ? 'warning' : 'neutral'}>
                      {item.status}
                    </GlassBadge>
                  </div>
                </div>
                {item.previous_oracle && (
                  <div className="rounded-xl px-2.5 py-1.5 font-mono" style={{ background: 'var(--lg-warning-soft)' }}>
                    旧预期: {JSON.stringify(item.previous_oracle)} → 新预期: {JSON.stringify(item.oracle)}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </GlassPanel>
  )
}
