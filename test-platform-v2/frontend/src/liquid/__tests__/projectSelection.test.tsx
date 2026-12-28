import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '@/stores/auth'
import LiquidShell from '../LiquidShell'
import { useProjectActions } from '../projectAccess'
import { useLiquidStore } from '../store'
import { useOpenCreatedRun } from '../useOpenCreatedRun'

const api = vi.hoisted(() => ({ access: vi.fn(), packs: vi.fn(), observations: vi.fn() }))
vi.mock('@/api/client', () => ({ default: { get: api.access } }))
vi.mock('@/api/qaAgent', () => ({ fetchQaPacks: api.packs }))
vi.mock('../components/AgentSidebar', () => ({ AgentSidebar: () => null }))
vi.mock('../components/OnboardingWizard', () => ({ OnboardingWizard: () => null }))
vi.mock('../components/ProjectSettingsDrawer', () => ({ ProjectSettingsDrawer: () => null }))

function Child() {
  const { activePackSlug, activeRunId } = useLiquidStore()
  const { execute, review } = useProjectActions()
  const project = useAuthStore(s => s.currentProjectId)
  api.observations(project, activePackSlug, activeRunId)
  return <p>{[activePackSlug, execute ? '执行' : '只读', review ? '评审' : '', activeRunId].filter(Boolean).join('/')}</p>
}

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  return render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/v3/workspace']}>
      <Routes>
        <Route element={<LiquidShell />}>
          <Route path="/v3/workspace" element={<Child />} />
          <Route path="/my-projects" element={<p>选择项目</p>} />
        </Route>
      </Routes>
    </MemoryRouter>
  </QueryClientProvider>)
}

const select = (user: number, project: number | null) =>
  useAuthStore.setState({ user: { id: user } as NonNullable<ReturnType<typeof useAuthStore.getState>['user']>, currentProjectId: project })
const demo = { slug: 'demo-webapp', db_bound: false }
const workspace = useLiquidStore.getState

describe('工作台身份和项目范围', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    useLiquidStore.setState(useLiquidStore.getInitialState())
    select(3, 7)
    vi.resetAllMocks()
    api.access.mockImplementation(async () => {
      const { user, currentProjectId } = useAuthStore.getState()
      return { user_id: user?.id, project_id: currentProjectId, execute: currentProjectId === 7,
        review: user?.id === 1, onboard: false, private_targets: false }
    })
    api.packs.mockImplementation(async () => [demo, {
      slug: useAuthStore.getState().currentProjectId === 7 ? 'repair' : 'loan', db_bound: true,
    }])
  })
  afterEach(() => {
    cleanup()
    localStorage.clear()
    sessionStorage.clear()
    useAuthStore.setState(useAuthStore.getInitialState())
    useLiquidStore.setState(useLiquidStore.getInitialState())
  })

  it('首次进入优先项目内配置，旧版全局选择及任务不影响起点', async () => {
    localStorage.setItem('aiqe-liquid-pack-slug', 'demo-webapp')
    sessionStorage.setItem('aiqe-active-run-id', 'run-foreign')
    mount()
    await screen.findByText('repair/执行')
    expect(api.observations.mock.calls.every(call => call[1] === 'repair' && !call[2])).toBe(true)
  })

  it('切换身份或项目时先隔离旧内容，再挂载匹配的工作台，返回后恢复明确选择', async () => {
    mount()
    await screen.findByText('repair/执行')
    act(() => {
      workspace().setActivePackSlug('demo-webapp')
      workspace().setActiveVersionId('v1')
      workspace().setActiveRunId('run-one')
      workspace().setProdWriteMode('demo:1', 'CONTROLLED_CANARY')
      workspace().openSettings()
    })
    await screen.findByText('demo-webapp/执行/run-one')
    act(() => select(3, 8))
    await screen.findByText('loan/只读')
    expect(workspace()).toMatchObject({ activeVersionId: '', activeRunId: '', settingsOpen: false, prodWriteModes: {} })
    expect(api.observations.mock.calls.filter(c => c[0] === 8).every(c => c[1] === 'loan' && !c[2])).toBe(true)
    act(() => select(1, 7))
    await screen.findByText('repair/执行/评审')
    act(() => select(3, 7))
    await screen.findByText('demo-webapp/执行/run-one')
    act(() => workspace().setActivePackSlug('repair'))
    expect(workspace().activeRunId).toBe('')
  })

  it('第一次仅有演示包，后来接入真实项目时不把自动默认值当作用户选择', async () => {
    api.packs.mockResolvedValueOnce([demo])
    const app = mount()
    await screen.findByText('demo-webapp/执行')
    app.unmount()
    useLiquidStore.setState(useLiquidStore.getInitialState())
    mount()
    await screen.findByText('repair/执行')
  })

  it('已失效的配置包及其任务不会短暂挂载', async () => {
    workspace().bindScope('3/7')
    workspace().setActivePackSlug('deleted')
    workspace().setActiveRunId('run-deleted')
    mount()
    await screen.findByText('repair/执行')
    expect(api.observations.mock.calls.every(c => c[1] === 'repair' && !c[2])).toBe(true)
  })

  it.each([[3, 8], [1, 7]])('拒绝不匹配的授权响应 %s/%s 并允许重试', async (user_id, project_id) => {
    api.access.mockResolvedValueOnce({ user_id, project_id, execute: true, review: true })
    mount()
    expect((await screen.findByRole('alert')).textContent).toContain('项目或用户已变化')
    expect(api.packs).not.toHaveBeenCalled()
    expect(api.observations).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    await screen.findByText('repair/执行')
  })

  it('无项目的用户可以直接进入项目选择页', async () => {
    select(3, null)
    mount()
    await screen.findByText('选择项目')
    expect(api.access).not.toHaveBeenCalled()
    expect(api.packs).not.toHaveBeenCalled()
  })

  it('迟到的复测结果不会覆盖另一个范围中同名配置或后来打开的报告', () => {
    workspace().bindScope('3/7')
    workspace().setActivePackSlug('shared')
    const { result } = renderHook(useOpenCreatedRun, { wrapper: MemoryRouter })
    const oldProject = result.current
    act(() => {
      workspace().bindScope('3/8')
      workspace().setActivePackSlug('shared')
    })
    act(() => oldProject('late'))
    expect(workspace().activeRunId).toBe('')
    const oldReport = result.current
    act(() => workspace().setActiveRunId('other'))
    act(() => oldReport('late'))
    expect(workspace().activeRunId).toBe('other')
    act(() => result.current('new'))
    expect(workspace().activeRunId).toBe('new')
  })
})
