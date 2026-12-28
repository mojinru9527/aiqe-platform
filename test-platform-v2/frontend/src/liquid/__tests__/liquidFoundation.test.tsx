import { ProjectAccess } from '../projectAccess'
import fs from 'node:fs'
import path from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EnvironmentManager } from '../components/EnvironmentManager'
import { OnboardingWizard } from '../components/OnboardingWizard'
import { ProjectSettingsDrawer } from '../components/ProjectSettingsDrawer'
import { TopDock } from '../components/TopDock'
import { importOnboardingDoc } from '../api'
import { useLiquidStore } from '../store'

vi.mock('@/api/environment', () => ({
  fetchEnvironments: vi.fn().mockResolvedValue([
    { id: 1, name: 'Test 测试环境', env_type: 'test', base_url: 'https://test.example.org', is_production: false },
    { id: 2, name: 'Prod 生产环境', env_type: 'prod', base_url: 'https://www.example.org', is_production: true },
  ]),
  createEnvironment: vi.fn().mockResolvedValue({ id: 3, name: 'Staging', env_type: 'staging', base_url: 'https://pre.example.org' }),
  updateEnvironment: vi.fn().mockResolvedValue({ id: 1 }),
  deleteEnvironment: vi.fn().mockResolvedValue({ deleted: true }),
}))

vi.mock('@/api/aiConfig', () => ({
  fetchAiProviders: vi.fn().mockResolvedValue([]),
  createAiProvider: vi.fn().mockResolvedValue({ id: 10 }),
  testAiProviderConnection: vi.fn().mockResolvedValue({ ok: true, latency_ms: 120 }),
}))

vi.mock('@/api/qaAgent', () => ({
  fetchQaPackDetail: vi.fn().mockResolvedValue({
    slug: 'demo-webapp',
    display_name: 'Demo WebApp',
    auth_profiles: [],
    target_boundary: { denied_paths: ['/pay', '/withdraw', '/refund'] },
  }),
}))

const mockUpsertPack = vi.fn().mockResolvedValue({
  version: { id: 'version1', version_code: 'v1.0.0' }, counts: { rules: 1, endpoints: 0, pages: 1 },
})

vi.mock('../api', () => ({
  completeOnboarding: (...args: unknown[]) => mockUpsertPack(...args),
  updatePackSafety: vi.fn().mockResolvedValue({ slug: 'demo-webapp' }),
  importOnboardingDoc: vi.fn().mockResolvedValue({
    source_type: 'prd_markdown',
    filename: 'prd.md',
    endpoints: [],
    rules: [{ id: 'DOC-01', title: '配置保存必须带 ETag 锁', detail: '', redline: false }],
    requirement_points: [],
    redline_count: 1,
    suggested_denied_paths: ['/pay', '/withdraw', '/refund'],
  }),
  discoverOnboarding: vi.fn().mockResolvedValue({
    target_url: 'https://staging.example.org',
    origin: 'https://staging.example.org',
    reachable: true,
    http_status: 200,
    latency_ms: 88,
    title: 'Demo Portal',
    fetch_error: '',
    discovered_routes: [{ url: 'https://staging.example.org/home', path: '/home' }],
    discovered_controls: [{ tag: 'button', type: 'button', identifier: 'go', selector: '#go', aria_label: '' }],
    discovered_xhr_endpoints: ['https://api-staging.example.org/api/v1/items'],
    suggested_allowed_origins: ['https://staging.example.org'],
    suggested_denied_paths: ['/pay', '/withdraw', '/refund'],
  }),
  runOnboardingPreflight: vi.fn().mockResolvedValue({
    pack_slug: 'demo-webapp',
    environment: 'test',
    status: 'READY',
    ok: true,
    checks: [
      { key: 'reachability', title: '多端网络可达性', ok: true, severity: 'BLOCKER', details: [] },
      { key: 'auth_readiness', title: '账号登录态与凭证槽位', ok: true, severity: 'WARN', details: [] },
      { key: 'security_guardrails', title: '安全红线策略校验', ok: true, severity: 'BLOCKER', details: {} },
      { key: 'llm_connectivity', title: 'LLM 模型连通配置', ok: true, severity: 'WARN', details: {} },
    ],
  }),
  listReleaseVersions: vi.fn().mockResolvedValue({ items: [] }),
  createReleaseVersion: vi.fn().mockResolvedValue({
    id: 'ver-1',
    version_code: 'v1.0.0',
    title: 'v1.0.0',
    pack_slug: 'demo-webapp',
    status: 'TESTING',
  }),
  saveOnboardingRules: vi.fn().mockResolvedValue({ applied_count: 3, items: [] }),
}))

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/v3/version']}>
        <ProjectAccess.Provider value={{ execute: true, review: true, onboard: true, private_targets: true }}>
          {ui}
        </ProjectAccess.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('PR-C FE-1 Liquid Glass Foundation', () => {
  afterEach(() => {
    cleanup()
  })

  beforeEach(() => {
    useLiquidStore.setState({
      theme: 'daylight',
      activePackSlug: 'demo-webapp',
      settingsOpen: false,
      settingsTab: 'envs',
      onboardingOpen: false,
      prodWriteModes: {},
    })
  })

  it('toggles strictly between Daylight Glass and Midnight Glass themes in TopDock', () => {
    render(wrap(<TopDock packs={[]} />))
    expect(screen.getByText('白昼玻璃')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('切换液态玻璃主题'))
    expect(useLiquidStore.getState().theme).toBe('midnight')
    expect(screen.getByText('暗夜玻璃')).toBeTruthy()
  })

  it('opens ProjectSettingsDrawer on Environments tab with prod dual-mode switch', async () => {
    useLiquidStore.getState().openSettings('envs')
    render(wrap(<ProjectSettingsDrawer />))
    await waitFor(() => expect(screen.getByText('Prod 生产环境')).toBeTruthy())

    const modeSelect = screen.getByLabelText('生产写策略-Prod 生产环境') as HTMLSelectElement
    expect(modeSelect.value).toBe('STRICT_READONLY')
    fireEvent.change(modeSelect, { target: { value: 'CONTROLLED_CANARY' } })
    await waitFor(() => expect(useLiquidStore.getState().prodWriteModes['demo-webapp:2']).toBe('CONTROLLED_CANARY'))
  })

  it('completes 3-step onboarding with site discovery, dynamic pack creation and mandatory preflight gate', async () => {
    const onComplete = vi.fn()
    render(wrap(<OnboardingWizard onComplete={onComplete} />))

    // Step 1 -> fill project & URL -> Step 2 (Discovery + PRD/OpenAPI import)
    fireEvent.change(screen.getByLabelText('项目名称'), { target: { value: 'Nova App' } })
    fireEvent.change(screen.getByLabelText('Web PC 测试地址'), { target: { value: 'https://staging.example.org' } })
    fireEvent.click(screen.getByText('下一步：自动勘探 / 导入资料'))
    fireEvent.click(screen.getByText('一键自动勘探环境'))
    await waitFor(() => expect(screen.getByText(/发现 1 个路由/)).toBeTruthy())
    fireEvent.change(screen.getByLabelText('PRD 需求要点导入'), { target: { value: '配置保存必须带 ETag 锁' } })

    // Step 2 -> Step 3 (verify imported PRD rule appears in review list)
    fireEvent.click(screen.getByText('下一步：AI 认知校对与一键体检'))
    expect(await screen.findByDisplayValue('配置保存必须带 ETag 锁')).toBeTruthy()
    const finishBtn = screen.getByRole('button', { name: /完成接入 · 进入版本测试工作台/ }) as HTMLButtonElement
    expect(finishBtn.disabled).toBe(true)

    fireEvent.click(screen.getByText('立即运行一键体检'))
    await waitFor(() => expect(finishBtn.disabled).toBe(false))

    fireEvent.click(finishBtn)
    await waitFor(() => expect(mockUpsertPack).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1))
  })

  it('accepts API alone and parses both sources before submitting a single intake transaction', async () => {
    mockUpsertPack.mockClear()
    const onComplete = vi.fn()
    render(wrap(<OnboardingWizard onComplete={onComplete} />))
    const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
    change('项目名称', 'Book API')
    change('API Base URL', 'https://example.test/api')
    fireEvent.click(screen.getByText('下一步：自动勘探 / 导入资料'))
    expect(screen.queryByText('一键自动勘探环境')).toBeNull()
    change('OpenAPI 文档地址', 'https://example.test/schema')
    change('PRD 需求要点导入', '配置保存必须带 ETag 锁')
    fireEvent.click(screen.getByText('下一步：AI 认知校对与一键体检'))
    await screen.findByDisplayValue('配置保存必须带 ETag 锁')
    expect(importOnboardingDoc).toHaveBeenLastCalledWith(expect.objectContaining({
      openapi_url: 'https://example.test/schema', content: '配置保存必须带 ETag 锁',
    }))
    fireEvent.click(screen.getByText('立即运行一键体检'))
    const done = screen.getByRole('button', { name: /完成接入/ }) as HTMLButtonElement
    await waitFor(() => expect(done.disabled).toBe(false))
    fireEvent.click(done)
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1))
    expect(mockUpsertPack).toHaveBeenCalledWith(expect.objectContaining({
      mode: 'create', slug: 'book-api', urls: { api_url: 'https://example.test/api' },
      routes: [], rules: [expect.objectContaining({ id: 'DOC-01' })],
    }))
  })

  it('keeps every Liquid Glass component/module under 250 lines', () => {
    const liquidDir = path.resolve(__dirname, '..')
    const walk = (dir: string): string[] => {
      const out: string[] = []
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (entry.name === '__tests__') continue
        const full = path.join(dir, entry.name)
        if (entry.isDirectory()) out.push(...walk(full))
        else if (/\.(ts|tsx)$/.test(entry.name)) out.push(full)
      }
      return out
    }
    const oversized = walk(liquidDir)
      .map((f) => ({ file: path.relative(liquidDir, f), lines: fs.readFileSync(f, 'utf-8').split('\n').length }))
      .filter((x) => x.lines > 250)
    expect(oversized).toEqual([])
  })

  it('renders EnvironmentManager add form cleanly', async () => {
    render(wrap(<EnvironmentManager />))
    await waitFor(() => expect(screen.getByText('Test 测试环境')).toBeTruthy())
    fireEvent.click(screen.getByText('新增环境'))
    expect(screen.getByLabelText('环境名称')).toBeTruthy()
  })
})
