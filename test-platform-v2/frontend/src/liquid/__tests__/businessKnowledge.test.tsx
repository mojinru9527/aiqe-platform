import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  amendBusiness, businessWorkspace, inheritBusiness, reviewBusiness, submitBusiness,
  type BusinessData, type Revision,
} from '../apiBusiness'
import type { UnifiedRunSnapshot, UnifiedRunStepRecord } from '../apiRuns'
import { BusinessEditor } from '../components/BusinessEditor'
import { BusinessFrames } from '../components/BusinessFrames'
import { BusinessImport } from '../components/BusinessImport'
import { BusinessReview, Correction } from '../components/BusinessReview'

vi.mock('../apiBusiness', async original => ({
  ...await original<typeof import('../apiBusiness')>(),
  amendBusiness: vi.fn(), reviewBusiness: vi.fn(), submitBusiness: vi.fn(),
  businessWorkspace: vi.fn(), inheritBusiness: vi.fn(),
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
function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={client}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider>
  }
}

afterEach(() => { cleanup(); vi.clearAllMocks() })
describe('业务知识在测试中的使用边界', () => {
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
