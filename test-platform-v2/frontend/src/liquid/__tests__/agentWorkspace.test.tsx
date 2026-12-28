import { ProjectAccess } from '../projectAccess'
import { RunCompletionBar } from '../components/RunCompletionBar'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useAuthStore } from '@/stores/auth'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AgentSidebar } from '../components/AgentSidebar'
import AgentWorkspacePage from '../pages/AgentWorkspacePage'
import { useLiquidStore } from '../store'
import { parseSseChunk } from '../useRunStream'

const mockCreateRun = vi.fn().mockResolvedValue({
  run_id: 'run-m2-1',
  pack_slug: 'demo-webapp',
  environment: 'test',
  status: 'RUNNING',
  session: { instruction: '验证核心页面主流程与视觉布局' },
  steps: [],
  events: [],
  artifacts: [],
  stream_url: '/api/v1/qa-agent/v2/runs/run-m2-1/events',
})
const mockGetRun = vi.fn()
const mockIntervene = vi.fn().mockResolvedValue({ run_id: 'run-m2-1', status: 'RUNNING', action: 'clarify' })

vi.mock('../apiRuns', () => ({
  createUnifiedRun: (...args: unknown[]) => mockCreateRun(...args),
  getUnifiedRun: (...args: unknown[]) => mockGetRun(...args),
  interveneUnifiedRun: (...args: unknown[]) => mockIntervene(...args),
  crystallizeUnifiedRun: vi.fn().mockResolvedValue({ compiled_case_id: 'c1', suite_id: 'gen-1', name: 'Suite', step_count: 2, yaml_spec: '', promoted: false }),
  listUnifiedRuns: vi.fn().mockResolvedValue({
    total: 1,
    items: [{ run_id: 'run-m2-1', title: '核心回归任务', pack_slug: 'demo-webapp', environment: 'test', mode: 'unified_run', status: 'COMPLETED', step_count: 2, failed_count: 0 }],
  }),
  getQaHealthSummary: vi.fn().mockResolvedValue({
    environment: 'test',
    target_url: 'https://test.example.test',
    env_status: 'healthy',
    env_latency_ms: 85,
    online_devices: 1,
    llm_ready: true,
    vlm_ready: true,
    model_name: 'gemini-2.5-pro',
  }),
  listQaDevices: vi.fn().mockResolvedValue({
    desktop_client: { device_id: 'desktop_chromium', platform: 'desktop', model: 'Chromium', status: 'ready' },
    devices: [{ device_id: 'pixel-8', platform: 'android', model: 'Pixel 8', status: 'ready', real_device: true }],
    summary: { total: 1, ready: 1, android: 1, ios: 0 },
  }),
  buildArtifactUrl: (runId: string, artifactId: string) => `/api/v1/qa-agent/v2/runs/${runId}/artifacts/${artifactId}`,
}))

vi.mock('@/api/environment', () => ({
  fetchEnvironments: vi.fn().mockResolvedValue([
    { id: 1, name: 'Test', env_type: 'test', base_url: 'https://test.example.test', is_production: false },
  ]),
}))

function wrap(ui: React.ReactElement, initialEntry = '/v3/workspace') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <ProjectAccess.Provider value={{ execute: true, review: true, onboard: true, private_targets: true }}>
          {ui}
        </ProjectAccess.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('M2 ChatGPT x Antigravity Agent Workspace', () => {
  afterEach(() => cleanup())

  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({ currentProjectId: 1 })
    useLiquidStore.setState({
      theme: 'daylight',
      activePackSlug: 'demo-webapp',
      activeEnvName: 'test',
      activeVersionId: '',
      activeRunId: '',
      sidebarCollapsed: false,
      onboardingOpen: false,
    })
  })

  it.each([
    ['GO', '暂无可固化的回放轨迹'],
    ['NO_GO', '未通过验收，无法固化回归'],
  ])('explains blocked replay for %s', (verdict, reason) => {
    render(wrap(<RunCompletionBar runId="run-test" releaseVerdict={verdict} canCrystallize={false} />))
    expect((screen.getByRole('button', { name: reason }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('parses SSE chunks across boundaries and skips comments', () => {
    const raw =
      ': keep-alive\n\n' +
      'id: 1\nevent: step_started\ndata: {"seq":1,"run_id":"r1","event_type":"step_started","payload":{"title":"S1"}}\n\n' +
      'id: 2\nevent: thought\ndata: {"seq":2,"run_id":"r1","event_type":"thought","payload":{"thought":"ok'
    const parsed = parseSseChunk(raw)
    expect(parsed.events).toHaveLength(1)
    expect(parsed.events[0].seq).toBe(1)
    expect(parsed.events[0].event_type).toBe('step_started')
    expect(parsed.remainder).toContain('id: 2')
  })

  it('renders clean empty state and launches a unified run on prompt submit', async () => {
    mockGetRun.mockResolvedValue({
      run_id: 'run-m2-1',
      pack_slug: 'demo-webapp',
      environment: 'test',
      status: 'COMPLETED',
      session: { instruction: '验证核心页面主流程与视觉布局', client_targets: ['desktop_chromium'] },
      steps: [],
      events: [],
      artifacts: [],
      stream_url: '/api/v1/qa-agent/v2/runs/run-m2-1/events',
    })

    render(wrap(<AgentWorkspacePage />))
    expect(screen.getByText('今天要测试什么？')).toBeTruthy()
    const input = screen.getByLabelText('输入自然语言测试目标')
    fireEvent.change(input, { target: { value: '验证核心页面主流程与视觉布局' } })
    fireEvent.click(screen.getByLabelText('发送测试目标'))

    await waitFor(() => expect(mockCreateRun).toHaveBeenCalledTimes(1))
    expect(useLiquidStore.getState().activeRunId).toBe('run-m2-1')
  })

  it('renders 2-pane active view with collapsed logs drawer by default and handles HITL gate', async () => {
    mockGetRun.mockResolvedValue({
      run_id: 'run-m2-1',
      pack_slug: 'demo-webapp',
      environment: 'test',
      status: 'AWAITING_CONFIRM',
      session: {
        instruction: '验证权限隔离与高危操作拦截',
        client_targets: ['desktop_chromium'],
        clarifications: [
          {
            question_id: 'confirm_stateful_scope',
            prompt: '检测到 L1 受控写操作，是否继续？',
            options: ['confirm_execute', 'downgrade_readonly'],
            blocking: true,
            resolved: false,
          },
        ],
      },
      steps: [
        {
          step_index: 0,
          step_id: 'SG-01',
          status: 'PASS',
          thought: '检查首页健康状态',
          assertions: [{ label: 'HTTP 200', passed: true }],
          duration_ms: 1200,
        },
        {
          step_index: 1,
          step_id: 'SG-02',
          status: 'FAIL',
          thought: '核验缓存头 ETag',
          observation: { reason: 'missing ETag' },
          duration_ms: 850,
        },
      ],
      events: [],
      artifacts: [],
      stream_url: '/api/v1/qa-agent/v2/runs/run-m2-1/events',
    })

    useLiquidStore.setState({ activeRunId: 'run-m2-1' })
    render(wrap(<AgentWorkspacePage />))

    await waitFor(() => expect(screen.getByRole('button', { name: /检查首页健康状态/ })).toBeTruthy())
    // Logs drawer is hidden by default
    expect(screen.getByText('HTTP 200')).toBeTruthy()
    expect(screen.queryByRole('button', { name: '断言' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '抓包与日志' }))
    expect(screen.getAllByText('HTTP 200')).toHaveLength(2)

    // Clicking step 2 switches right screen
    fireEvent.click(screen.getByRole('button', { name: /核验缓存头 ETag/ }))
    expect(screen.getByText('missing ETag')).toBeTruthy()

    // Resolving HITL gate calls interveneUnifiedRun
    fireEvent.click(screen.getByRole('button', { name: '确认执行（含自动回滚）' }))
    await waitFor(() =>
      expect(mockIntervene).toHaveBeenCalledWith('run-m2-1', {
        action: 'clarify',
        payload: { answers: { confirm_stateful_scope: 'confirm_execute' } },
      }),
    )
  })

  it('renders minimalist AgentSidebar with history, nav entries, and 2-theme toggle', async () => {
    render(wrap(<AgentSidebar packs={[{ slug: 'demo-webapp', display_name: 'Demo WebApp', suites_count: 1 } as never]} />))
    expect(screen.getByText('新建测试')).toBeTruthy()
    await waitFor(() => expect(screen.getByText('核心回归任务')).toBeTruthy())
    expect(screen.getByText('版本验收')).toBeTruthy()
    expect(screen.getByText('项目知识库')).toBeTruthy()
    expect(screen.getByText('自动化用例')).toBeTruthy()
    expect(screen.getByText('版本档案')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('切换液态玻璃主题'))
    expect(useLiquidStore.getState().theme).toBe('midnight')
  })
})
