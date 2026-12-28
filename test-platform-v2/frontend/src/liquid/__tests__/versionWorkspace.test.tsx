import { ProjectAccess } from '../projectAccess'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import api from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createReleaseVersion, listOrchestrateSessions, listReleaseVersions } from '../api'
import VersionWorkspacePage from '../pages/VersionWorkspacePage'
import { useLiquidStore } from '../store'

const mockUpdateEnv = vi.fn().mockResolvedValue({ id: 2, prod_write_mode: 'CONTROLLED_CANARY' })
vi.mock('@/api/environment', () => ({
  fetchEnvironments: vi.fn().mockResolvedValue([
    { id: 1, name: 'Test 测试环境', env_type: 'test', base_url: 'https://test.example.org', is_production: false, prod_write_mode: 'STRICT_READONLY' },
    { id: 2, name: 'Prod 生产环境', env_type: 'prod', base_url: 'https://www.example.org', is_production: true, prod_write_mode: 'STRICT_READONLY' },
  ]),
  updateEnvironment: (...args: unknown[]) => mockUpdateEnv(...args),
}))

const mockSignoff = vi.fn().mockResolvedValue({
  id: 'ver-1',
  version_code: 'v2.6.0',
  title: '核心隔离与限流',
  pack_slug: 'demo-webapp',
  status: 'CONDITIONAL_GO',
  signed_by: 'qa.lead',
  sign_note: 'ok',
  waiver: { reason: 'P2 样式延后', approver: 'PM' },
  fed_back_count: 3,
})

const mockFeedback = vi.fn().mockResolvedValue({ applied_count: 1, items: [] })
const mockUpdateRevision = vi.fn().mockImplementation((_id: string, body: { cases: unknown[] }) =>
  Promise.resolve({
    revision_id: 'rev-db-1',
    pack_slug: 'demo-webapp',
    version_code: 'v2.6.0',
    revision: 1,
    title: 'v2.6.0 Rev 1',
    selected_playbooks: ['security_baseline'],
    cases: body.cases,
    coverage: { total_points: 1, covered_points: 1, coverage_rate: 1.0, uncovered_point_ids: [] },
    diff_summary: { ADDED: 1 },
    revision_proof: 'e'.repeat(64),
  }),
)
const mockCancelSession = vi.fn().mockResolvedValue({ session_id: 'orch-persisted-1', state: 'CANCELLED' })
const mockImpact = vi.fn().mockResolvedValue({
  pack_slug: 'demo-webapp',
  overall_risk: 'L1',
  recommended_targets: [{ target_ref: 'smoke_core' }],
})

const mockReviewRevision = vi.fn().mockResolvedValue({
  revision_id: 'rev-db-1',
  pack_slug: 'demo-webapp',
  version_code: 'v2.6.0',
  revision: 1,
  title: 'v2.6.0 Rev 1',
  review_status: 'REVIEWED_FROZEN',
  reviewed_by: 'qa.lead',
  selected_playbooks: ['security_baseline'],
  cases: [
    {
      case_id: 'FUNC-REQ-01',
      dimension: 'functional',
      priority: 'P0',
      title: '需求核验：登录消息列表',
      preconditions: '',
      steps: [],
      oracle: { status: 200 },
      playbook_id: '',
      requirement_ref: 'REQ-01',
      status: 'NOT_RUN',
      diff_status: 'ADDED',
      previous_oracle: null,
      blocks_release: true,
    },
  ],
  coverage: { total_points: 1, covered_points: 1, coverage_rate: 1.0, uncovered_point_ids: [] },
  diff_summary: { ADDED: 1 },
  revision_proof: 'f'.repeat(64),
})

const mockExecuteRevision = vi.fn().mockResolvedValue({
  session_id: 'evalexec-1',
  trace_count: 1,
  round_summary: { round_no: 1, total_active: 1, executed_count: 1, reused_pass_count: 0, passed: 1, failed: 0, needs_verify: 0, pending_backend: 0, blocked: 0, not_run: 0, pass_rate: 1, environment: 'test', mode: 'incremental', target_url: 'https://test.example.org', session_id: 'evalexec-1', executed_at: '2026-12-24T00:00:00Z' },
  revision: {
    revision_id: 'rev-db-1',
    pack_slug: 'demo-webapp',
    version_code: 'v2.6.0',
    revision: 1,
    title: 'v2.6.0 Rev 1',
    review_status: 'REVIEWED_FROZEN',
    reviewed_by: 'qa.lead',
    rounds_summary: [{ round_no: 1, total_active: 1, executed_count: 1, reused_pass_count: 0, passed: 1, failed: 0, needs_verify: 0, pending_backend: 0, blocked: 0, not_run: 0, pass_rate: 1, environment: 'test', mode: 'incremental', target_url: 'https://test.example.org', session_id: 'evalexec-1', executed_at: '2026-12-24T00:00:00Z' }],
    selected_playbooks: ['security_baseline'],
    cases: [
      {
        case_id: 'FUNC-REQ-01',
        dimension: 'functional',
        priority: 'P0',
        title: '需求核验：登录消息列表',
        preconditions: '',
        steps: [],
        oracle: { status: 200 },
        playbook_id: '',
        requirement_ref: 'REQ-01',
        status: 'PASS',
        evidence_source: 'AUTO',
        evidence_note: 'AI 实跑通过：HTTP 200',
        diff_status: 'ADDED',
        previous_oracle: null,
        blocks_release: true,
      },
    ],
    coverage: { total_points: 1, covered_points: 1, coverage_rate: 1.0, uncovered_point_ids: [] },
    diff_summary: { ADDED: 1 },
    revision_proof: 'f'.repeat(64),
  },
})

vi.mock('../api', () => ({
  getVersionReadiness: vi.fn().mockResolvedValue({
    version_id: 'ver-1',
    version_code: 'v2.6.0',
    pack_slug: 'demo-webapp',
    version_status: 'TESTING',
    requirements: { total: 1, covered: 1, coverage_rate: 1, ready_count: 1, in_dev_count: 0, blocked_count: 0 },
    review: { has_revision: true, revision_id: 'rev-db-1', revision_no: 1, review_status: 'REVIEWED_FROZEN', reviewed_by: 'qa.lead', reviewed_at: null, review_note: '' },
    execution: { total_active: 1, executed_count: 1, auto_count: 1, manual_count: 0, pass_count: 1, manual_pass_count: 0, fail_count: 0, manual_fail_count: 0, needs_verify_count: 0, pending_backend_count: 0, blocked_count: 0, not_run_count: 0, stale_count: 0, pass_rate: 1, p0_total: 1, p0_passed: 1, p0_completion_rate: 1, trace_steps_count: 1, rounds_summary: [] },
    defects: { open_p0: 0, open_p1: 0, open_p2: 0, total_open: 0, fixed_count: 0 },
    canary: { residue_detected: false },
    stages: [
      { key: 'requirements', label: '需求拆解', status: 'DONE' },
      { key: 'review', label: '评测评审', status: 'DONE' },
      { key: 'execution', label: '执行取证', status: 'DONE' },
      { key: 'defects', label: '缺陷收敛', status: 'DONE' },
      { key: 'signoff', label: '门禁签发', status: 'IN_PROGRESS' },
    ],
    blocking_gates: [],
    can_go: false,
    can_conditional_go: true,
    recommended_verdict: 'GO',
  }),
  getVersionAcceptanceReport: vi.fn().mockResolvedValue({
    version: { id: 'ver-1', version_code: 'v2.6.0', title: '核心隔离与限流', pack_slug: 'demo-webapp', status: 'TESTING', signed_by: null, signed_at: null, sign_note: '', waiver: {}, fed_back_count: 0, created_at: null, updated_at: null },
    readiness: null,
    cases_matrix: [],
    defects: [],
    knowledge_feedback: [],
    generated_at: '2026-12-24T00:00:00Z',
    report_digest: 'a'.repeat(64),
    markdown: '# 版本验收交付报告：v2.6.0',
  }),
  reviewEvalRevision: (...args: unknown[]) => mockReviewRevision(...args),
  executeEvalRevision: (...args: unknown[]) => mockExecuteRevision(...args),
  manualVerifyEvalCase: vi.fn(),
  runStandaloneSandboxProbe: vi.fn().mockResolvedValue({ run_id: 'probe-2', session_id: 'probe-2', outcome: 'PASS', duration_ms: 20, stdout: 'ok', stderr: '', blocked_reason: '', trace_steps: [] }),
  listReleaseVersions: vi.fn().mockResolvedValue({
    total: 1,
    items: [
      {
        id: 'ver-1',
        project_id: 1,
        version_code: 'v2.6.0',
        title: '核心隔离与限流',
        pack_slug: 'demo-webapp',
        status: 'TESTING',
        signed_by: null,
        signed_at: null,
        sign_note: '',
        waiver: {},
        fed_back_count: 0,
        created_at: null,
        updated_at: null,
      },
    ],
  }),
  createReleaseVersion: vi.fn(),
  signoffReleaseVersion: (...args: unknown[]) => mockSignoff(...args),
  listOrchestrateSessions: vi.fn().mockResolvedValue({
    total: 1,
    items: [{ session_id: 'orch-persisted-1', state: 'EXECUTE' }],
  }),
  createOrchestratePlan: vi.fn().mockResolvedValue({
    session_id: 'orch-persisted-1',
    state: 'PLAN_FROZEN',
    plan_digest: 'a'.repeat(64),
  }),
  executeOrchestrateSession: vi.fn().mockResolvedValue({ session_id: 'orch-persisted-1', state: 'REPORT' }),
  analyzeChangeImpact: (...args: unknown[]) => mockImpact(...args),
  cancelOrchestrateSession: (...args: unknown[]) => mockCancelSession(...args),
  runSandboxProbe: vi.fn().mockResolvedValue({
    run_id: 'probe-1',
    outcome: 'PASS',
    duration_ms: 42,
    stdout: 'sandbox probe ok',
    stderr: '',
    blocked_reason: '',
    trace_steps: [],
  }),
  getFeedbackCandidates: vi.fn().mockResolvedValue({
    session_id: 'orch-persisted-1',
    pack_slug: 'demo-webapp',
    total: 1,
    items: [
      {
        candidate_id: 'rule-1',
        item_type: 'rule',
        title: '沉淀回归断言：配置保存必须校验 ETag',
        detail: '缺少 ETag 响应头',
        payload: { source: 'session_finding' },
      },
    ],
  }),
  getLatestEvalRevision: vi.fn().mockResolvedValue(null),
  updateEvalRevision: (...args: unknown[]) => mockUpdateRevision(...args),
  getOrchestrateTrace: vi.fn().mockResolvedValue({
    session_id: 'orch-persisted-1',
    total_steps: 1,
    steps: [
      {
        id: 'tr-1',
        step_index: 0,
        step_id: 'SG-01',
        status: 'FAIL',
        thought: '检查配置保存接口乐观锁响应头',
        action: { method: 'GET', url: '/api/config' },
        observation: { http_status: 200, reason: 'ETag header missing' },
        assertions: [],
        screenshot_path: 'sg01.png',
        duration_ms: 95,
        created_at: null,
      },
    ],
  }),
  getOrchestrateReproPack: vi.fn().mockResolvedValue({
    session_id: 'orch-persisted-1',
    playwright_repro_script: 'print("repro")',
  }),
  getOrchestrateReleaseDecision: vi.fn().mockResolvedValue({
    release_verdict: 'NO_GO',
    blocking_gates: ['PRODUCT_DEFECT_FAIL:1'],
  }),
  listAdversarialPlaybooks: vi.fn().mockResolvedValue({
    total: 2,
    items: [
      {
        playbook: {
          playbook_id: 'security_baseline',
          title: '安全基线 Playbook（鉴权）',
          category: 'security',
          severity: 'P0',
          description: '',
          default_enabled: true,
          requires_canary_only_in_prod: false,
          checks: [],
        },
        matched_score: 2,
        matched_reasons: [],
        recommended: true,
      },
    ],
  }),
  generateEvalRevision: vi.fn().mockResolvedValue({
    revision_id: 'rev-db-1',
    pack_slug: 'demo-webapp',
    version_code: 'v2.6.0',
    revision: 1,
    title: 'v2.6.0 Rev 1',
    selected_playbooks: ['security_baseline'],
    cases: [
      {
        case_id: 'FUNC-REQ-01',
        dimension: 'functional',
        priority: 'P0',
        title: '需求核验：登录消息列表',
        preconditions: '',
        steps: [],
        oracle: { status: 200 },
        playbook_id: '',
        requirement_ref: 'REQ-01',
        status: 'PASS',
        diff_status: 'ADDED',
        previous_oracle: null,
        blocks_release: true,
      },
    ],
    coverage: { total_points: 1, covered_points: 1, coverage_rate: 1.0, uncovered_point_ids: [] },
    diff_summary: { ADDED: 1 },
    revision_proof: 'b'.repeat(64),
  }),
  diffEvalRevision: vi.fn().mockResolvedValue({
    revision: {
      pack_slug: 'demo-webapp',
      version_code: 'v2.6.0',
      revision: 2,
      title: 'v2.6.0 Rev 2',
      selected_playbooks: ['security_baseline'],
      cases: [
        {
          case_id: 'FUNC-REQ-01',
          dimension: 'functional',
          priority: 'P0',
          title: '需求核验：登录消息列表',
          preconditions: '',
          steps: [],
          oracle: { status: 200, etag: true },
          playbook_id: '',
          requirement_ref: 'REQ-01',
          status: 'STALE_NEED_RETEST',
          diff_status: 'MODIFIED',
          previous_oracle: { status: 200 },
          blocks_release: true,
        },
      ],
      coverage: { total_points: 1, covered_points: 1, coverage_rate: 1.0, uncovered_point_ids: [] },
      diff_summary: { MODIFIED: 1 },
      revision_proof: 'c'.repeat(64),
    },
    execution_scope: { selected_count: 1 },
  }),
  runRootCauseDrilldown: vi.fn().mockResolvedValue({
    case_id: 'SG-01',
    title: '检查配置保存接口乐观锁响应头',
    severity: 'P1',
    phenomenon: 'ETag header missing',
    root_cause_category: 'MISSING_OPTIMISTIC_LOCK',
    root_cause_summary: '目标接口缺少 ETag 乐观锁',
    fix_suggestion: '增加 ETag 并在 PUT 校验 If-Match',
    confidence: 0.89,
    diagnostic_steps: [{ step_no: 1, kind: 'header_inspection', summary: '响应头缺少 ETag', evidence: {} }],
    redacted_evidence_refs: [],
    card_proof: 'd'.repeat(64),
  }),
  submitOrchestrateFeedback: (...args: unknown[]) => mockFeedback(...args),
}))

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/v3/version']}>
        <ProjectAccess.Provider value={{ execute: true, review: true, onboard: true, private_targets: true }}>
          <VersionWorkspacePage />
        </ProjectAccess.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('PR-D FE-2 Version Testing Workspace', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  beforeEach(() => {
    vi.clearAllMocks()
    vi.spyOn(api, 'get').mockResolvedValue(new Blob(['png'], { type: 'image/png' }))
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:verified-screenshot'
      static revokeObjectURL = vi.fn()
    })
    useAuthStore.setState({ currentProjectId: 1 })
    useLiquidStore.setState({
      theme: 'daylight',
      activePackSlug: 'demo-webapp',
      activeEnvName: 'test',
      activeVersionId: 'ver-1',
      prodWriteModes: {},
    })
  })

  it('切换到没有历史任务的新版本时清空旧会话、观察和未提交的输入', async () => {
    const base = await listReleaseVersions('demo-webapp')
    const second = { ...base.items[0], id: 'ver-2', version_code: 'v2.7.0' }
    vi.mocked(listReleaseVersions).mockResolvedValue({ total: 2, items: [...base.items, second] })
    const first = await listOrchestrateSessions()
    vi.mocked(listOrchestrateSessions).mockImplementation(async params =>
      params?.version_id === 'ver-2' ? { total: 0, items: [] } : first)
    try {
      renderPage()
      await screen.findByText(/沉淀回归断言/)
      fireEvent.change(screen.getByLabelText('补充反哺规则'), { target: { value: '旧版未提交的内容' } })
      fireEvent.change(screen.getByLabelText('选择测试版本'), { target: { value: 'ver-2' } })
      await screen.findByText('暂无历史会话')
      await waitFor(() => expect(screen.queryByText(/沉淀回归断言/)).toBeNull())
      expect((screen.getByLabelText('补充反哺规则') as HTMLInputElement).value).toBe('')
      expect(screen.queryByText('MISSING_OPTIMISTIC_LOCK')).toBeNull()
    } finally {
      vi.mocked(listReleaseVersions).mockResolvedValue(base)
      vi.mocked(listOrchestrateSessions).mockResolvedValue(first)
    }
  })

  it('创建新版本后刷新版本列表时不混入上一版的轨迹、候选或阻塞原因', async () => {
    const versions = await listReleaseVersions('demo-webapp')
    const previous = await listOrchestrateSessions()
    const second = { ...versions.items[0], id: 'ver-new', version_code: 'v3.0.0' }
    vi.mocked(createReleaseVersion).mockResolvedValue(second)
    vi.mocked(listOrchestrateSessions).mockImplementation(async params =>
      params?.version_id === second.id ? { total: 0, items: [] } : previous)
    try {
      renderPage()
      await screen.findByText(/沉淀回归断言/)
      await screen.findByText('PRODUCT_DEFECT_FAIL:1')
      await screen.findByText(/检查配置保存接口乐观锁响应头/)
      fireEvent.click(screen.getByRole('button', { name: '新建版本' }))
      fireEvent.change(screen.getByLabelText('版本号'), { target: { value: second.version_code } })
      vi.mocked(listReleaseVersions).mockImplementation(async () => {
        await new Promise(resolve => setTimeout(resolve, 150))
        return { total: 2, items: [second, ...versions.items] }
      })
      fireEvent.click(screen.getByRole('button', { name: '确认新建' }))
      await waitFor(() => expect((screen.getByLabelText('选择测试版本') as HTMLSelectElement).value).toBe(second.id))
      await screen.findByText('暂无历史会话')
      expect(screen.queryByText(/沉淀回归断言/)).toBeNull()
      expect(screen.queryByText(/检查配置保存接口乐观锁响应头/)).toBeNull()
      expect(screen.queryByText('PRODUCT_DEFECT_FAIL:1')).toBeNull()
    } finally {
      vi.mocked(listReleaseVersions).mockResolvedValue(versions)
      vi.mocked(listOrchestrateSessions).mockResolvedValue(previous)
    }
  })

  it('switches production dual-mode banner and runs Rev1 -> Rev2 incremental diff', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('检查配置保存接口乐观锁响应头', { exact: false })).toBeTruthy())

    // Switch to prod and verify dual-mode banner + DB persistence
    fireEvent.change(screen.getByLabelText('切换目标环境'), { target: { value: 'prod' } })
    expect(screen.getByText(/生产严格只读保护模式/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText('生产双档模式切换'), { target: { value: 'CONTROLLED_CANARY' } })
    await waitFor(() => expect(mockUpdateEnv).toHaveBeenCalledWith(2, { prod_write_mode: 'CONTROLLED_CANARY' }))

    // Impact analysis + Generate Rev 1 -> Freeze Review -> Execute -> inline edit case -> compute Rev 2 diff
    fireEvent.change(screen.getByLabelText('需求条目'), { target: { value: '1. 登录消息列表加载成功' } })
    fireEvent.click(screen.getByText('变更影响分析'))
    await waitFor(() => expect(mockImpact).toHaveBeenCalledTimes(1))
    expect(screen.getByText(/受影响目标 1 项/)).toBeTruthy()

    fireEvent.click(screen.getByText('生成结构化评测集'))
    await waitFor(() => expect(screen.getByText('Rev 1')).toBeTruthy())
    fireEvent.click(screen.getByLabelText('编辑用例-FUNC-REQ-01'))
    fireEvent.change(screen.getByLabelText('编辑预期-FUNC-REQ-01'), { target: { value: '返回 200 且带 ETag' } })
    fireEvent.click(screen.getByText('持久化保存'))
    await waitFor(() => expect(mockUpdateRevision).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByText('评审通过并冻结基线'))
    await waitFor(() => expect(mockReviewRevision).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByText(/增量执行（实跑/))
    await waitFor(() => expect(mockExecuteRevision).toHaveBeenCalledTimes(1))
    expect(screen.getByText('AI 实跑')).toBeTruthy()

    expect(screen.queryByLabelText('编辑用例-FUNC-REQ-01')).toBeNull()
    fireEvent.click(screen.getByText('生成 Rev 2 增量 Diff'))
    await waitFor(() => expect(screen.getByText('STALE_NEED_RETEST')).toBeTruthy())
  })

  it('drills into root cause, cancels session, submits dynamic flywheel feedback, and signs CONDITIONAL_GO', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText(/#1 SG-01/)).toBeTruthy())
    expect((await screen.findByAltText('步骤 SG-01 截屏缩略图')).getAttribute('src')).toBe('blob:verified-screenshot')
    expect(api.get).toHaveBeenCalledWith(expect.stringContaining('/artifacts/sg01.png'), expect.objectContaining({ responseType: 'blob' }))

    fireEvent.click(screen.getByText(/#1 SG-01/))
    fireEvent.click(screen.getByText('根因下钻'))
    await waitFor(() => expect(screen.getByText('MISSING_OPTIMISTIC_LOCK')).toBeTruthy())

    fireEvent.click(screen.getByText('开启实时轮询'))
    expect(screen.getByText('暂停实时轮询')).toBeTruthy()

    fireEvent.click(screen.getByText('终止执行'))
    await waitFor(() => expect(mockCancelSession).toHaveBeenCalledTimes(1))

    await waitFor(() => expect(screen.getByText(/沉淀回归断言/)).toBeTruthy())
    fireEvent.click(screen.getByText('一键反哺入库'))
    await waitFor(() => expect(mockFeedback).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByText('签发本版本结论'))
    fireEvent.click(screen.getByText('有条件通过'))
    fireEvent.change(screen.getByLabelText('豁免原因'), { target: { value: 'P2 样式微调下版本修复' } })
    fireEvent.change(screen.getByLabelText('审批人'), { target: { value: 'PM Alex' } })
    fireEvent.click(screen.getByText('确认签发并归档'))
    await waitFor(() => expect(mockSignoff).toHaveBeenCalledTimes(1))
  })
})
