import { ProjectAccess } from '../projectAccess'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AutomationsPage from '../pages/AutomationsPage'
import KnowledgePage from '../pages/KnowledgePage'
import ReleasesArchivePage from '../pages/ReleasesArchivePage'
import { useLiquidStore } from '../store'

const mockReviewHeal = vi.fn().mockResolvedValue({ proposal_id: 'heal-1', status: 'APPROVED' })
const mockCompile = vi.fn().mockResolvedValue({
  id: 'cmp-1',
  goal: '首页图片巡检',
  yaml_spec: 'suite_id: img-smoke\nsteps: []',
  sandbox_status: 'NOT_RUN',
})
const mockSandboxRun = vi.fn().mockResolvedValue({ compiled: { id: 'cmp-1' }, run: { outcome: 'PASS' } })
const mockToggleSchedule = vi.fn().mockResolvedValue({ id: 'sch-1', suite_id: 'smoke-core', enabled: true })
const mockSavePrefs = vi.fn().mockResolvedValue({
  pack_slug: 'demo-webapp',
  required_suite_ids: ['smoke-core'],
  alert_channel: 'feishu',
  alert_webhook: 'https://open.example.com/hook/demo',
  notify_on_fail_only: true,
})

vi.mock('@/api/qaAgent', () => ({
  fetchQaPackDetail: vi.fn().mockResolvedValue({
    slug: 'demo-webapp',
    display_name: 'Demo WebApp',
    suites: [
      { suite_id: 'smoke-core', name: '核心冒烟回归', description: '只读冒烟', category: 'smoke', risk_level: 'L0', environment: 'test', step_count: 3, tags: ['smoke'] },
    ],
    sources: {
      business_rules: [
        { id: 'rule-1', title: '多账号零串号红线', detail: '切号后不得残留草稿' },
        { id: 'fb-2', title: '配置保存需带 ETag', detail: '评测反哺沉淀' },
      ],
      knowledge_docs: ['docs/spec.md'],
      openapi_files: ['openapi.yaml'],
      swagger_urls: [],
      lanhu_project: '',
    },
  }),
  fetchCompiledCases: vi.fn().mockResolvedValue([
    { id: 'cmp-1', goal: '首页图片巡检', yaml_spec: 'suite_id: img-smoke', sandbox_status: 'PASS' },
  ]),
  fetchQaSchedules: vi.fn().mockResolvedValue([
    { id: 'sch-1', suite_id: 'smoke-core', enabled: false },
  ]),
  compileQaCase: (...args: unknown[]) => mockCompile(...args),
  sandboxRunCompiledCase: (...args: unknown[]) => mockSandboxRun(...args),
  launchQaRun: vi.fn().mockResolvedValue({ suite_id: 'smoke-core', outcome: 'PASS' }),
  createQaSchedule: vi.fn(),
  toggleQaSchedule: (...args: unknown[]) => mockToggleSchedule(...args),
}))

vi.mock('../apiRuns', async origin => ({
  ...await origin<typeof import('../apiRuns')>(),
  getPackExtensions: vi.fn().mockResolvedValue({
    pack_slug: 'demo-webapp', extra_systems: {}, custom_probes: [], cross_checks: [],
  }),
}))

vi.mock('../apiBusiness', async origin => ({
  ...await origin<typeof import('../apiBusiness')>(),
  businessWorkspace: vi.fn().mockResolvedValue({
    pack_slug: 'demo-webapp', environment: 'test', documents: [], signals: [], roles: [],
    endpoints: [], revisions: [], impacts: {},
  }),
}))

vi.mock('../apiKnowledge', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../apiKnowledge')>()),
  effectiveKnowledge: vi.fn().mockResolvedValue({ items: [
    { id: 'rule-1', title: '多账号零串号红线', detail: '切号后不得残留草稿', source: 'pack_baseline' },
    { id: 'kfb-1', title: '持久化反哺规则：配置保存需带 ETag', detail: '评测反哺入库', source: 'feedback_flywheel' },
  ] }),
}))

vi.mock('../api', () => ({
  listHealProposals: vi.fn().mockResolvedValue({
    total: 1,
    items: [
      {
        proposal_id: 'heal-1',
        pack_slug: 'demo-webapp',
        session_id: 'orch-1',
        status: 'PENDING_REVIEW',
        page_ref: 'support',
        control_ref: 'send_btn',
        old_selector: '.old-btn',
        new_selector: '[data-testid="send"]',
        confidence: 0.92,
        reviewer: '',
        review_note: '',
      },
    ],
    approved_patch_bundle: { approved_count: 1, yaml_snippet: 'pages:\n  support: {}' },
  }),
  reviewHealProposal: (...args: unknown[]) => mockReviewHeal(...args),
  listKnowledgeFeedback: vi.fn().mockResolvedValue({
    total: 1,
    items: [
      {
        id: 'kfb-1',
        version_id: 'ver-2',
        session_id: 'orch-1',
        pack_slug: 'demo-webapp',
        item_type: 'rule',
        title: '持久化反哺规则：配置保存需带 ETag',
        payload: { source: 'session_finding', detail: '评测反哺入库' },
        applied_by: 'qa.lead',
        applied_at: '2026-12-23T12:00:00Z',
      },
    ],
  }),
  getAutomationPrefs: vi.fn().mockResolvedValue({
    pack_slug: 'demo-webapp',
    required_suite_ids: [],
    alert_channel: 'webhook',
    alert_webhook: '',
    notify_on_fail_only: true,
  }),
  saveAutomationPrefs: (...args: unknown[]) => mockSavePrefs(...args),
  listReleaseVersions: vi.fn().mockResolvedValue({
    total: 1,
    items: [
      {
        id: 'ver-2',
        project_id: 1,
        version_code: 'v2.6.0',
        title: '全栈验收版',
        pack_slug: 'demo-webapp',
        status: 'GO',
        signed_by: 'qa.lead',
        signed_at: '2026-12-23T12:00:00Z',
        sign_note: '全绿通过',
        waiver: {},
        fed_back_count: 4,
        created_at: null,
        updated_at: null,
      },
    ],
  }),
  listDefectLedger: vi.fn().mockResolvedValue({
    total: 3,
    items: [
      { fingerprint: 'aaaa1111bbbb', severity: 'P0', status: 'VERIFIED_FIXED', title: '越权直连漏洞', root_cause: '', fix_suggestion: '', first_version_id: 'ver-1', last_version_id: 'ver-2' },
      { fingerprint: 'cccc2222dddd', severity: 'P1', status: 'OPEN', title: '配置接口缺 ETag', root_cause: '未返回 ETag', fix_suggestion: '增加 If-Match', first_version_id: 'ver-1', last_version_id: 'ver-2' },
      { fingerprint: 'eeee3333ffff', severity: 'P0', status: 'OPEN', title: '新发窄屏溢出', root_cause: '容器未截断', fix_suggestion: '增加 overflow-x-hidden', first_version_id: 'ver-2', last_version_id: 'ver-2' },
    ],
  }),
}))

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ProjectAccess.Provider value={{ execute: true, review: true, onboard: true, private_targets: true }}>
          {ui}
        </ProjectAccess.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('PR-E FE-3 Memory Asset Pages', () => {
  afterEach(() => {
    cleanup()
  })

  beforeEach(() => {
    vi.clearAllMocks()
    useLiquidStore.setState({ activePackSlug: 'demo-webapp', activeEnvName: 'test' })
  })

  it('renders KnowledgePage provenance tags and approves self-heal selector proposals', async () => {
    render(wrap(<KnowledgePage />))
    await screen.findByRole('button', { name: '生效规则 0' })
    await screen.findByText('多账号零串号红线')
    expect(screen.getAllByText('初始导入').length).toBeGreaterThanOrEqual(1)
    await waitFor(() => expect(screen.getByText('持久化反哺规则：配置保存需带 ETag')).toBeTruthy())
    expect(screen.getAllByText('评测反哺')).toHaveLength(2)
    expect(screen.queryByText('配置保存需带 ETag')).toBeNull()

    fireEvent.click(screen.getByText('批准'))
    await waitFor(() => expect(mockReviewHeal).toHaveBeenCalledWith('heal-1', 'APPROVED', '已人工确认选择器有效'))
  })

  it('renders AutomationsPage with NL compile, trial run, and recurring schedule toggle', async () => {
    render(wrap(<AutomationsPage />))
    await waitFor(() => expect(screen.getByText('核心冒烟回归')).toBeTruthy())

    fireEvent.change(screen.getByLabelText('自然语言生成自动化目标'), { target: { value: '检查首屏图片' } })
    fireEvent.click(screen.getByText('自然语言生成自动化用例'))
    await waitFor(() => expect(mockCompile).toHaveBeenCalledTimes(1))

    fireEvent.click(await screen.findByText('保存并试跑'))
    await waitFor(() => expect(mockSandboxRun).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByText('开启定时巡检'))
    await waitFor(() => expect(mockToggleSchedule).toHaveBeenCalledTimes(1))

    fireEvent.change(screen.getByLabelText('群告警通道'), { target: { value: 'feishu' } })
    fireEvent.change(screen.getByLabelText('群告警 Webhook 地址'), { target: { value: 'https://open.example.com/hook/demo' } })
    fireEvent.click(screen.getByText('保存告警配置'))
    await waitFor(() => expect(mockSavePrefs).toHaveBeenCalledTimes(1))
  })

  it('renders ReleasesArchivePage cross-version 3-column defect ledger and release timeline', async () => {
    render(wrap(<ReleasesArchivePage />))
    await waitFor(() => expect(screen.getByText('越权直连漏洞')).toBeTruthy())
    expect(screen.getByText('配置接口缺 ETag')).toBeTruthy()
    expect(screen.getByText('新发窄屏溢出')).toBeTruthy()
    expect(screen.getByText('遗留复现 1')).toBeTruthy()
    expect(screen.getByText('本轮新发现 1')).toBeTruthy()
    expect(screen.getByText(/v2\.6\.0/)).toBeTruthy()
  })
})
