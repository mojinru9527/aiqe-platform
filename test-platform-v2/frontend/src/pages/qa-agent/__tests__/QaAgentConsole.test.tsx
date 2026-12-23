import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  fetchQaPacks: vi.fn(),
  createQaSchedule: vi.fn(),
  fetchQaPackDetail: vi.fn(),
  fetchQaRuns: vi.fn(),
  fetchQaRunDetail: vi.fn(),
  fetchQaKnowledgeOverview: vi.fn(),
  launchQaRun: vi.fn(),
  launchQaAgentTask: vi.fn(),
  cancelQaRun: vi.fn(),
  preflightQaPack: vi.fn(),
  launchQaExplore: vi.fn(),
  nlDispatchQa: vi.fn(),
  planQaRequirement: vi.fn(),
  crystallizeQaAgentRun: vi.fn(),
  createDefectFromQaRun: vi.fn(),
  fetchAiResolve: vi.fn(),
  toastSuccess: vi.fn(),
  toastWarning: vi.fn(),
  toastError: vi.fn(),
}))

vi.mock('@/api/qaAgent', () => ({
  fetchQaPacks: (...a: unknown[]) => mocks.fetchQaPacks(...a),
  fetchQaPackDetail: (...a: unknown[]) => mocks.fetchQaPackDetail(...a),
  createQaSchedule: (...a: unknown[]) => mocks.createQaSchedule(...a),
  fetchQaAccounts: async () => [],
  fetchQaSchedules: async () => [],
  syncQaLanhu: async () => ({ jobs: [] }),
  fetchQaRuns: (...a: unknown[]) => mocks.fetchQaRuns(...a),
  fetchQaRunDetail: (...a: unknown[]) => mocks.fetchQaRunDetail(...a),
  fetchQaKnowledgeOverview: (...a: unknown[]) => mocks.fetchQaKnowledgeOverview(...a),
  launchQaRun: (...a: unknown[]) => mocks.launchQaRun(...a),
  launchQaAgentTask: (...a: unknown[]) => mocks.launchQaAgentTask(...a),
  cancelQaRun: (...a: unknown[]) => mocks.cancelQaRun(...a),
  preflightQaPack: (...a: unknown[]) => mocks.preflightQaPack(...a),
  launchQaExplore: (...a: unknown[]) => mocks.launchQaExplore(...a),
  nlDispatchQa: (...a: unknown[]) => mocks.nlDispatchQa(...a),
  planQaRequirement: (...a: unknown[]) => mocks.planQaRequirement(...a),
  crystallizeQaAgentRun: (...a: unknown[]) => mocks.crystallizeQaAgentRun(...a),
  createDefectFromQaRun: (...a: unknown[]) => mocks.createDefectFromQaRun(...a),
  qaArtifactUrl: (r: string, a: string) => `/api/v1/qa-agent/runs/${r}/artifacts/${a}`,
}))

vi.mock('@/api/aiConfig', () => ({
  fetchAiResolve: (...a: unknown[]) => mocks.fetchAiResolve(...a),
}))

vi.mock('sonner', () => ({
  toast: { success: mocks.toastSuccess, warning: mocks.toastWarning, error: mocks.toastError },
}))

vi.mock('@/pages/schedule', () => ({ default: () => null }))
const { default: TasksPage } = await import('../TasksPage')
const { default: ProjectSetupPage } = await import('../ProjectSetupPage')

describe('TasksPage（资深测试 AI Agent 任务中心 V4.5）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchQaPacks.mockResolvedValue([
      {
        slug: 'demo-webapp',
        display_name: 'Demo Web 平台',
        description: '通用声明式配置包',
        platforms: ['api', 'web', 'admin'],
        environments: { test: { name: 'test', is_production: false, web_url: 'https://app.example.test', api_url: 'https://api.example.test', admin_url: 'https://admin.example.test' } },
        risk_policy: { l0_auto_run: true, l1_require_template_approval: true, l1_require_teardown: true, l2_require_human_confirm: true, forbid_prod_writes: true },
        target_boundary: { allowed_origins: ['https://api.example.test'], prod_origins: [], denied_paths: [], allowed_read_post_paths: [], max_response_bytes: 4194304, default_headers: {} },
        suite_count: 3,
        suites: [
          { suite_id: 'admin-66-menus', name: '运营后台 16 域 66 菜单批量自动巡检（L0）', description: '全量后台巡检', category: 'patrol', risk_level: 'L0', environment: 'test', step_count: 1, tags: ['admin', '66-menus'] },
          { suite_id: 'prod-check', name: '生产只读巡检（L2）', description: '需人工确认', category: 'i18n', risk_level: 'L2', environment: 'prod_readonly', template_hash: 'd'.repeat(64), step_count: 1, tags: ['prod'] },
          { suite_id: 'l1-mock-hidden', name: '模拟离线套件', description: '仅本地单测', category: 'regression', risk_level: 'L1', environment: 'test', step_count: 2, tags: ['l1', 'local-mock-only'] },
        ],
        db_bound: true,
      },
    ])
    mocks.fetchQaRuns.mockResolvedValue([])
    mocks.fetchQaRunDetail.mockResolvedValue({
      id: 'run-001', project_id: 1, pack_slug: 'demo-webapp', suite_id: 'admin-66-menus',
      suite_name: '运营后台 16 域 66 菜单批量自动巡检（L0）', mode: 'patrol', environment: 'test',
      risk_level: 'L0', approval_status: 'AUTO_APPROVED', status: 'COMPLETED', outcome: 'PASS',
      total_cases: 1, passed_cases: 1, failed_cases: 0, blocked_cases: 0, summary: {}, cases: [], artifacts: [],
    })
    mocks.fetchQaKnowledgeOverview.mockResolvedValue({
      pack_slug: 'demo-webapp',
      display_name: 'Demo Web 平台',
      api_catalog_total: 900,
      api_services: { 'core-service': 197, 'content-service': 3 },
      business_rule_count: 12,
      knowledge_files: [{ name: '01_architecture.md', size_chars: 1200, preview: 'ok' }],
    })
    mocks.fetchAiResolve.mockResolvedValue({ configured: true, provider: { id: 1, name: 'DeepSeek', model: 'deepseek-v4-flash' } })
    mocks.launchQaRun.mockResolvedValue({
      id: 'run-001', project_id: 1, pack_slug: 'demo-webapp', suite_id: 'admin-66-menus',
      suite_name: '运营后台 16 域 66 菜单批量自动巡检（L0）', mode: 'patrol', environment: 'test',
      risk_level: 'L0', approval_status: 'AUTO_APPROVED', status: 'COMPLETED', outcome: 'PASS',
      total_cases: 1, passed_cases: 1, failed_cases: 0, blocked_cases: 0, summary: {}, cases: [], artifacts: [],
    })
    mocks.preflightQaPack.mockResolvedValue({
      pack_slug: 'demo-webapp',
      environment: 'test',
      status: 'READY',
      ok: true,
      checks: [{ name: 'reachability:web_url', ok: true, severity: 'BLOCKER', detail: 'HTTP 200', latency_ms: 42 }],
      unblock_actions: [],
    })
    mocks.planQaRequirement.mockResolvedValue({
      pack_slug: 'demo-webapp',
      display_name: 'CamelTv 体育平台',
      requirement_summary: '篮球首页新增热门联赛筛选',
      risk_level: 'L0',
      test_points: [
        { id: 'TP-01', category: 'positive', title: '篮球首页返回热门分组', method: 'api', target_hint: '/basketball-service/ee/sports_live/home_match', expected: '返回 200 且 hot_group 非空', requires_auth: false, selected: true },
      ],
      ambiguities: ['请确认空态展示文案'],
      recommended_instruction: '逐条验证篮球首页',
      ai_used: true,
      model: 'deepseek-v4-flash',
    })
    mocks.launchQaAgentTask.mockResolvedValue({
      id: 'agent-001', project_id: 1, pack_slug: 'demo-webapp', suite_id: 'react-agent',
      suite_name: 'AI 自主核验：篮球首页新增热门联赛筛选', mode: 'react_agent', environment: 'test',
      risk_level: 'L0', approval_status: 'AUTO_APPROVED', status: 'COMPLETED', outcome: 'PASS',
      total_cases: 2, passed_cases: 2, failed_cases: 0, blocked_cases: 0,
      summary: { instruction: '逐条验证篮球首页', agent_summary: '全部通过', agent_answer_markdown: 'TP-01 PASS' },
      cases: [], artifacts: [],
    })
  })

  it('L0 套件一键免审批直接执行，L2 套件弹出人工确认提示，且自动隐藏 local-mock-only 套件', async () => {
    render(
      <MemoryRouter>
        <TasksPage />
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByText(/运营后台 16 域 66 菜单批量自动巡检/)).toBeTruthy())
    expect(screen.getByText(/AI 模型：deepseek-v4-flash/)).toBeTruthy()
    expect(screen.queryByText(/模拟离线套件/)).toBeNull()

    const buttons = screen.getAllByRole('button', { name: /立即执行/ })
    expect(buttons).toHaveLength(2)
    fireEvent.click(buttons[0])
    await waitFor(() => expect(mocks.launchQaRun).toHaveBeenCalledWith(expect.objectContaining({ suite_id: 'admin-66-menus' })))

    fireEvent.click(buttons[1])
    await waitFor(() => expect(screen.getByText(/L2 高风险任务确认/)).toBeTruthy())
    expect(mocks.launchQaRun).toHaveBeenCalledTimes(1)
    expect(mocks.fetchQaKnowledgeOverview).toHaveBeenCalledTimes(1)
    expect(mocks.fetchQaRunDetail).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认并立即执行' }))
    await waitFor(() => expect(mocks.launchQaRun).toHaveBeenLastCalledWith(
      expect.objectContaining({ human_confirmed: true, template_hash: 'd'.repeat(64), suite_id: 'prod-check' }),
    ))
  })

  it('计划绑定完整指令，改动球类后必须重新预览，不能截断尾部条件', async () => {
    const response = {
      executed: false, requires_confirm: false, runs: [],
      plan: {
        intent: 'verify', summary: '同一篇稿件逐端核验', plan_digest: 'a'.repeat(64),
        plan_steps: ['主站投放检查'], selected_suite_ids: ['cross-end-sync'], risk_level: 'L0', ai_used: false,
      },
    }
    mocks.nlDispatchQa.mockResolvedValue(response)
    render(<MemoryRouter><TasksPage /></MemoryRouter>)
    const input = await screen.findByLabelText('业务核验目标')
    const preview = screen.getByRole('button', { name: '多套件规划' })
    const prompt = '主站资讯' + '测试'.repeat(300) + '篮球'
    fireEvent.change(input, { target: { value: prompt } })
    fireEvent.click(preview)
    const start = await screen.findByRole('button', { name: '按此计划执行套件' })
    expect(mocks.nlDispatchQa).toHaveBeenCalledWith(expect.objectContaining({ instruction: prompt, execute: false }))
    fireEvent.change(input, { target: { value: prompt.replace('篮球', '足球') } })
    expect(document.contains(start)).toBe(false)
    fireEvent.click(preview)
    fireEvent.click(await screen.findByRole('button', { name: '按此计划执行套件' }))
    await waitFor(() => expect(mocks.nlDispatchQa).toHaveBeenLastCalledWith(
      expect.objectContaining({ plan_digest: response.plan.plan_digest, execute: true, instruction: prompt.replace('篮球', '足球') }),
    ))
    fireEvent.change(input, { target: { value: '稿'.repeat(1601) } })
    expect((preview as HTMLButtonElement).disabled).toBe(true)
    expect((input as HTMLInputElement).value).toHaveLength(1601)
    expect(screen.getByRole('alert').textContent).toMatch(/超过 1600/)
  })

  it('多条运行中的记录只发一次批量轮询，完成后停止刷新', async () => {
    const makeRuns = (status: string) => ['job-1', 'job-2'].map(id => ({
      id, suite_id: 'cross-end-sync', suite_name: '资讯 ' + id, mode: 'suite', status,
      outcome: status === 'RUNNING' ? 'NOT_RUN' : 'PASS', total_cases: 1, passed_cases: 0, failed_cases: 0,
      blocked_cases: 0, cases: [], artifacts: [], summary: {}, progress: {},
    }))
    mocks.fetchQaRuns.mockResolvedValueOnce(makeRuns('RUNNING')).mockResolvedValue(makeRuns('COMPLETED'))
    render(<MemoryRouter><TasksPage /></MemoryRouter>)
    await waitFor(() => expect(mocks.fetchQaRuns).toHaveBeenCalledTimes(2), { timeout: 3500 })
    expect(mocks.fetchQaRuns).toHaveBeenLastCalledWith({ run_ids: 'job-1,job-2', limit: 100 }, expect.any(AbortSignal))
    expect(mocks.fetchQaRunDetail).not.toHaveBeenCalled()
    expect(screen.queryByText('执行中 RUNNING')).toBeNull()
  })

  it('巡检授权绑定当前环境和模板，变更轮次或套件时清除确认', async () => {
    const [pack] = await mocks.fetchQaPacks()
    mocks.fetchQaPackDetail.mockResolvedValue({
      ...pack, sources: { business_rules: [] },
      suites: [...pack.suites, { suite_id: 'event', name: '需要具体事件', tags: ['requires-event'] }],
    })
    render(<MemoryRouter initialEntries={['/?tab=schedule']}><ProjectSetupPage /></MemoryRouter>)
    await screen.findByRole('option', { name: /生产只读巡检/ })
    expect(screen.queryByRole('option', { name: /模拟离线|需要具体事件/ })).toBeNull()
    const change = (value: string) => fireEvent.change(screen.getByLabelText('巡检套件'), { target: { value } })
    const button = screen.getByRole('button', { name: '新建定时巡检' }) as HTMLButtonElement
    const confirm = () => screen.getByRole('checkbox', { name: /确认 prod_readonly 环境的 L2 巡检授权/ })
    change('prod-check')
    expect(button.disabled).toBe(true)
    fireEvent.click(confirm())
    expect(button.disabled).toBe(false)
    fireEvent.change(screen.getByLabelText(/最大轮次/), { target: { value: '2' } })
    expect(button.disabled).toBe(true)
    fireEvent.click(confirm())
    change('admin-66-menus')
    change('prod-check')
    expect(button.disabled).toBe(true)
    fireEvent.click(confirm())
    fireEvent.click(button)
    await waitFor(() => expect(mocks.createQaSchedule).toHaveBeenCalledWith(expect.objectContaining({
      suite_id: 'prod-check', environment: 'prod_readonly', template_hash: 'd'.repeat(64),
      human_confirmed: true, max_runs: 2,
    })))
    await waitFor(() => expect(button.disabled).toBe(true))
  })

  it('支持环境预检与 V4.5 新需求两段式拆点确认执行', async () => {
    render(
      <MemoryRouter>
        <TasksPage />
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByText(/运营后台 16 域 66 菜单批量自动巡检/)).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: /环境预检/ }))
    await waitFor(() => expect(mocks.preflightQaPack).toHaveBeenCalledWith('demo-webapp', 'test'))
    await waitFor(() => expect(screen.getByText(/环境预检：READY/)).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: /新需求两段式测试/ }))
    fireEvent.click(screen.getByRole('button', { name: /填入示例新需求/ }))
    fireEvent.click(screen.getByRole('button', { name: /AI 拆解测试点矩阵/ }))
    await waitFor(() => expect(mocks.planQaRequirement).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByText(/篮球首页返回热门分组/)).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: /确认测试点并由 AI 逐条执行/ }))
    await waitFor(() => expect(mocks.launchQaAgentTask).toHaveBeenCalled())
  })
})
