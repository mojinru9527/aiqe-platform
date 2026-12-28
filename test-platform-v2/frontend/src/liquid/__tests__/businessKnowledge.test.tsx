import { ProjectAccess } from '../projectAccess'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  amendBusiness, businessWorkspace, inheritBusiness, reviewBusiness, simulateCandidate, submitBusiness,
  type BusinessData, type Revision,
} from '../apiBusiness'
import type { UnifiedRunSnapshot, UnifiedRunStepRecord } from '../apiRuns'
import { assertionCounts, assertionLabel, assertionResult } from '../assertionResult'
import { AssertionCounts } from '../components/AssertionStatus'
import { AgentLogsDrawer } from '../components/AgentLogsDrawer'
import { BusinessKnowledge } from '../components/BusinessKnowledge'
import { BusinessReport } from '../components/BusinessReport'
import { PlanProvenanceBar } from '../components/PlanProvenanceBar'
import { BusinessEditor } from '../components/BusinessEditor'
import { BusinessFrames } from '../components/BusinessFrames'
import { BusinessImport } from '../components/BusinessImport'
import { BusinessReview, Correction } from '../components/BusinessReview'

vi.mock('../apiBusiness', async original => ({
  ...await original<typeof import('../apiBusiness')>(),
  amendBusiness: vi.fn(), reviewBusiness: vi.fn(), submitBusiness: vi.fn(),
  businessWorkspace: vi.fn(), inheritBusiness: vi.fn(), simulateCandidate: vi.fn(),
}))
vi.mock('../api', () => ({
  listReleaseVersions: async () => ({ items: [
    { id: 'v1', version_code: '1.0', title: '上一版' },
    { id: 'v2', version_code: '2.0', title: '本版' },
  ] }),
}))
vi.mock('../components/ArtifactImage', () => ({
  ArtifactImage: ({ src, alt }: { src: string; alt: string }) => <img alt={alt} src={src} />,
}))

const scope = { pack_slug: 'branch', version_id: 'v2', environment: 'test' }
const live: Revision = {
  id: 'r1', status: 'approved', title: '转交核验', author: 'author', edge_ids: [4],
  provenance: { origin: 'manual' }, rule_key: 'transfer', created_at: '2026-01-01',
  definition: {
    title: '转交核验', rule_key: 'transfer', aliases: ['转交核验'], subject_label: '回单', identity: 'ref',
    sources: [{ name: 'main', path: '/receipt/{ref}', bindings: { ref: '$subject' } }],
    checks: [{ id: 'state', source: 'main', label: '转交状态', kind: 'eq', field: 'state', expected: 'DONE' }],
  },
}
const pending: Revision = { ...live, id: 'r2', status: 'pending', parent_id: live.id }
const data: BusinessData = {
  ...scope, revisions: [live], documents: [], signals: [], impacts: {}, roles: [],
  endpoints: [{ path: '/receipt/{ref}', params: [{ name: 'ref', in: 'path', required: true }] }],
}
function setup(overrides = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={client}><MemoryRouter>
      <ProjectAccess.Provider value={{ execute: true, review: true, onboard: true, private_targets: true, ...overrides }}>
        {children}
      </ProjectAccess.Provider>
    </MemoryRouter></QueryClientProvider>
  }
}

afterEach(() => { cleanup(); vi.clearAllMocks() })
describe('业务知识在测试中的使用边界', () => {
  it('区分知识检索和计划取数，只列出绑定的接口，过滤页面和重复路径', () => {
    render(<PlanProvenanceBar provenance={{
      mode: 'BUSINESS_CHECK', matched_endpoints_count: 4,
      business_binding: { sources: [
        { path: '/orders/{orderNo}' }, { path: '/notes/{orderNo}', channel: 'api' },
        { path: '/notes/{orderNo}', channel: 'api' }, { path: '/screen', channel: 'h5' },
      ] },
    }} />)
    const toggle = screen.getByRole('button', { name: /检索到 4 个接口 · 计划绑定 2 个接口/ })
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getAllByText('GET /notes/{orderNo}')).toHaveLength(1)
    expect(screen.queryByText(/screen/)).toBeNull()
  })

  it('在摘要区分各明细的同名检查，保留行号中的连接符', () => {
    const checks = [
      { id: 'count-A-1', label: '核对数量', kind: 'sum', status: 'FAIL', expected: 2, actual: 3 },
      { id: 'count-B', label: '核对数量', kind: 'sum', status: 'FAIL', expected: 3, actual: 2 },
      { id: 'source-other', label: '关联缺失', status: 'BLOCKED', reason: 'other · other 返回对象的身份与关联键不符' },
      { id: 'elapsed-A-1', source: 'ledger', label: '完成时限', kind: 'elapsed_lte', status: 'PASS',
        expected: { from: '2026-12-12T13:00:00Z', seconds_lte: 75 }, expected_from: 'main.createdAt',
        actual: [0, 75], exclusion_examples: [{ accountId: 'other', action: 'VOID' }] },
      { id: 'elapsed-B', source: 'ledger', label: '完成时限', kind: 'elapsed_lte', status: 'FAIL',
        expected: { from: '2026-12-12T13:00:00Z', seconds_lte: 75 }, expected_from: 'line.createdAt', actual: [] },
    ]
    const snapshot = {
      ...scope, run_id: 'test-report',
      session: { planning_provenance: { business_binding: {
        ...live.definition, lines: 'items', line_key: 'lineNo', subject: 'R49', edge_ids: [4],
      } } },
      report: { sub_goal_results: [{ mode: 'business_check', evidence: { business_result: {
        checks, diagnostics: { 'source-other': '/receipts/{no} 返回的 shopId 与 main.shopId 不符' },
      } } }] },
    } as unknown as UnifiedRunSnapshot
    render(<BusinessReport snapshot={snapshot} />, { wrapper: setup() })
    expect(screen.getByText('按 items 逐行核对 · 行号 lineNo')).toBeTruthy()
    expect(screen.getByText('明细 A-1 · 核对数量').closest('summary')?.textContent).toContain('实测 3')
    expect(screen.getByText('明细 B · 核对数量').closest('summary')?.textContent).toContain('实测 2')
    expect(screen.getByText('关联缺失').closest('summary')?.textContent).toContain('shopId 与 main.shopId 不符')
    expect(screen.queryByText(/other · other/)).toBeNull()
    expect(screen.getByText('明细 A-1 · 完成时限').closest('summary')?.textContent).toContain('0 至 75 秒　实测 0 秒、75 秒')
    expect(screen.getByText('明细 B · 完成时限').closest('summary')?.textContent).toContain('无对应事件')
    expect(screen.getByText('ledger · 预期来自 当前明细的 createdAt')).toBeTruthy()
    expect(screen.getByText('ledger · 预期来自 主记录的 createdAt')).toBeTruthy()
    expect(screen.getByText('accountId = other、action = VOID')).toBeTruthy()
  })

  it('缺少证据和跳过不计作业务失败，步骤计数与日志状态一致', () => {
    const assertions = [
      { passed: false, status: 'BLOCKED', label: '回单未找到' },
      { passed: false, status: 'SKIPPED', expected: 0 },
      { status: 'PASS', expected: { score: 1 } },
      { passed: false, status: 'FAIL' },
    ]
    const counts = assertionCounts(assertions)
    expect(counts).toEqual({ blocked: 1, failed: 1, skipped: 1 })
    expect(assertionCounts([{ passed: true }, { passed: false }, {}])).toEqual({ blocked: 1, failed: 1, skipped: 0 })
    expect(assertionResult({ status: 'FAIL', passed: true }).label).toBe('失败')
    expect(assertionLabel({}, 2)).toBe('断言 #3')
    const step = { step_id: 'check', step_index: 0, status: 'BLOCKED', assertions }
    render(<><AssertionCounts counts={counts} />
      <AgentLogsDrawer step={step} selectedStepIdx={0} events={[]} onClose={() => {}} /></>)
    for (const text of ['失败 1 项', '缺证 1 项', '跳过 1 项', '缺证', '跳过', '0', '{"score":1}', 'PASS', 'FAIL']) {
      expect(screen.getByText(text)).toBeTruthy()
    }
  })

  it('过期依赖不计入生效规则，无兼容历史证据时提示重新取数', async () => {
    vi.mocked(businessWorkspace).mockResolvedValue({
      ...data, revisions: [{ ...live, issue: '依赖失效' }, pending],
      impacts: { transfer: { run_count: 1, run_ids: ['run-1'], suite_ids: [] } },
    })
    vi.mocked(simulateCandidate).mockResolvedValue({
      total: 1, unavailable: 1, baseline: live.id, flipped: 0, historical_flipped: 0,
      items: [{ run_id: 'run-1', reason: '旧投影与新契约不兼容' }],
    })
    render(<BusinessKnowledge scope={scope} />, { wrapper: setup() })
    await screen.findByText('生效规则 0')
    fireEvent.click(screen.getByText('用历史证据试算候选'))
    await screen.findByText('没有可用于比较的历史证据，需按新规则重新取数。')
    expect(screen.queryByText(/判定变化 0 次/)).toBeNull()
    fireEvent.click(screen.getByText('需复核 1'))
    expect(screen.getByText('依赖失效')).toBeTruthy()
    expect(screen.queryByText('提交纠错')).toBeNull()
  })

  it('未绑定的中间凭证会阻止提交，补齐并调整取数顺序后才能送审', () => {
    const rule = { ...live, definition: {
      ...live.definition, sources: [
        ...live.definition.sources,
        { name: 'journal', path: '/entries/{traceId}', bindings: { traceId: '' }, joins: { traceId: '' } },
        { name: 'lookup', path: '/lookups/{ref}', bindings: { ref: 'main.ref' }, joins: { ref: 'main.ref' } },
      ], checks: [{ ...live.definition.checks[0], source: 'journal' }],
    } }
    render(<BusinessEditor scope={scope} data={data} editing={{ source: rule }} saved={vi.fn()} close={vi.fn()} />,
      { wrapper: setup() })
    const submit = screen.getByRole('button', { name: '提交待审规则' })
    expect(screen.getByRole('alert').textContent).toContain('traceId 尚未绑定上游来源')
    fireEvent.click(screen.getByRole('checkbox', { name: /已逐项核对身份/ }))
    expect(submit.hasAttribute('disabled')).toBe(true)
    for (const label of ['请求参数 · traceId', '关联键 · traceId']) {
      fireEvent.change(screen.getByLabelText(label), { target: { value: 'lookup.traceId' } })
    }
    expect(screen.getByRole('alert').textContent).toContain('需先配置并读取对应来源')
    fireEvent.click(screen.getByLabelText('上移来源 lookup'))
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.click(screen.getByRole('checkbox', { name: /已逐项核对身份/ }))
    expect(submit.hasAttribute('disabled')).toBe(false)
  })

  it('编辑时基线发生变化，不能悄悄换成新父修订', () => {
    const component = (item: BusinessData) => <BusinessEditor scope={scope} data={item} editing={{ source: live }}
      saved={vi.fn()} close={vi.fn()} />
    const { rerender } = render(component(data), { wrapper: setup() })
    const confirm = screen.getByRole('checkbox', { name: /已逐项核对身份/ })
    const submit = screen.getByRole('button', { name: '提交待审规则' })
    fireEvent.click(confirm)
    expect(submit.hasAttribute('disabled')).toBe(false)
    fireEvent.change(screen.getByLabelText('自然语言叫法'), { target: { value: '转交核验、回单转交' } })
    expect(submit.hasAttribute('disabled')).toBe(true)
    fireEvent.click(confirm)
    rerender(component({ ...data, revisions: [{ ...live, id: 'r3' }] }))
    expect(screen.getByRole('alert').textContent).toContain('生效规则已变化')
    expect(submit.hasAttribute('disabled')).toBe(true)
    expect(submitBusiness).not.toHaveBeenCalled()
  })

  it('提交带任务依据的纠错，必须经过独立的确认操作才能发布', async () => {
    vi.mocked(amendBusiness).mockResolvedValue(pending)
    vi.mocked(reviewBusiness).mockResolvedValue({ ...pending, status: 'approved' })
    const done = vi.fn()
    const { rerender } = render(<Correction scope={scope} revision="r1" run="run-55" saved={done} />, { wrapper: setup() })
    fireEvent.change(screen.getByLabelText('规则纠错'), { target: { value: '增加别名 回单转交' } })
    fireEvent.click(screen.getByText('提交纠错'))
    await waitFor(() => expect(done).toHaveBeenCalledWith(pending))
    expect(amendBusiness).toHaveBeenCalledWith({ ...scope, revision_id: 'r1', run_id: 'run-55', text: '增加别名 回单转交' })
    rerender(<BusinessReview scope={scope} row={pending} edit={vi.fn()} saved={done} />)
    fireEvent.click(screen.getByText('批准生效'))
    expect(reviewBusiness).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('确认批准生效'))
    await waitFor(() => expect(reviewBusiness).toHaveBeenCalledWith('r2', { ...scope, action: 'approve', note: '' }))
  })

  it('跨版本引入只列生效项，由后端复制，目标版本仍需评审', async () => {
    vi.mocked(businessWorkspace).mockResolvedValue({ ...data, version_id: 'v1', revisions: [
      live, { ...pending, title: '不可引入' }, { ...live, id: 'r4', title: '过期条目', issue: '依赖已变化' },
    ] })
    vi.mocked(inheritBusiness).mockResolvedValue(pending)
    const saved = vi.fn()
    render(<BusinessImport scope={scope} saved={saved} />, { wrapper: setup() })
    await screen.findByRole('option', { name: /上一版/ })
    expect(screen.queryByRole('option', { name: /本版/ })).toBeNull()
    expect(businessWorkspace).not.toHaveBeenCalled()
    fireEvent.change(screen.getByRole('combobox', { name: '来源版本' }), { target: { value: 'v1' } })
    await screen.findByText('依赖已变化')
    expect(screen.queryByText('不可引入')).toBeNull()
    expect(businessWorkspace).toHaveBeenCalledWith({ ...scope, version_id: 'v1' })
    fireEvent.click(screen.getByText('引入并提交评审'))
    await waitFor(() => expect(saved.mock.calls[0]?.[0]).toEqual(pending))
    expect(inheritBusiness).toHaveBeenCalledWith(live.id, scope)
    expect(reviewBusiness).not.toHaveBeenCalled()
  })

  it('分别展示每端截图、断言和摘要，保留真实的单端失败', () => {
    const snapshot = {
      run_id: 'run-22',
      artifacts: ['m', 'a'].map(id => ({ id, step_id: id, kind: 'screenshot', mime_type: 'image/png', sha256: id.repeat(64) })),
      session: { planning_provenance: { business_binding: { sources: [
        { name: 'm', channel: 'h5' }, { name: 'a', channel: 'admin' },
      ] } } },
    } as unknown as UnifiedRunSnapshot
    const step = { assertions: [
      { source: 'm', label: '客户端', passed: false }, { source: 'a', label: '状态', passed: true },
    ] } as unknown as UnifiedRunStepRecord
    render(<BusinessFrames step={step} snapshot={snapshot} />)
    const frames = screen.getAllByRole('figure')
    expect(frames).toHaveLength(2)
    expect(frames[0].textContent).toContain('客户端 · 失败')
    expect(frames[1].textContent).toContain('状态 · 通过')
    expect(screen.getByAltText('H5 页面证据').getAttribute('src')).toContain('run-22/artifacts/m')
    expect(screen.getByAltText('管理后台 页面证据').getAttribute('src')).toContain('run-22/artifacts/a')
    expect(screen.getAllByText(/SHA-256/)).toHaveLength(2)
  })
})

describe('当前项目中的学习权限', () => {
  it('只读成员仍能查看关系和证据，不出现修改或审批按钮', async () => {
    vi.mocked(businessWorkspace).mockResolvedValue(data)
    render(<BusinessKnowledge scope={scope} />, { wrapper: setup({ execute: false, review: false, onboard: false }) })
    expect(await screen.findByText(live.title)).toBeTruthy()
    expect(screen.getByText(/只读成员/)).toBeTruthy()
    expect(screen.getByText(/复核 1 个数据来源/)).toBeTruthy()
    for (const name of ['从其他版本引入', '建立业务检查', '编辑草案', '提交纠错', '撤销规则']) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
  })

  it('测试员可以纠错、起草和试算，不能审批自己的提议', async () => {
    vi.mocked(businessWorkspace).mockResolvedValue({
      ...data, revisions: [live, pending], impacts: { transfer: { run_count: 1, run_ids: ['run-1'], suite_ids: [] } },
    })
    render(<BusinessKnowledge scope={scope} />, { wrapper: setup({ review: false, onboard: false }) })
    expect(await screen.findByText(/你可以起草或提交纠错/)).toBeTruthy()
    expect(screen.getByRole('button', { name: '建立业务检查' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '用历史证据试算候选' })).toBeTruthy()
    for (const name of ['批准生效', '驳回']) expect(screen.queryByRole('button', { name })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '生效规则 1' }))
    expect(screen.getByRole('button', { name: '提交纠错' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: '撤销规则' })).toBeNull()
  })

  it('只有知识管理权限的成员可以评审，不据此获取任务执行权限', async () => {
    vi.mocked(businessWorkspace).mockResolvedValue({ ...data, revisions: [pending] })
    render(<BusinessKnowledge scope={scope} />, { wrapper: setup({ execute: false, review: true, onboard: false }) })
    expect(await screen.findByRole('button', { name: '批准生效' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '驳回' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: '建立业务检查' })).toBeNull()
    expect(screen.queryByRole('button', { name: '编辑草案' })).toBeNull()
  })
})
