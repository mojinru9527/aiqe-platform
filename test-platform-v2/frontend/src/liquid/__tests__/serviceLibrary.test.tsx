import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { browseLibrary, sampleLibrary, type ContractLibrary } from '../apiBusiness'
import { ServiceLibrary } from '../components/ServiceLibrary'

const permissions = vi.hoisted(() => ({ review: true, onboard: true, private_targets: true }))
vi.mock('../projectAccess', () => ({ useProjectActions: () => permissions }))
vi.mock('../apiBusiness', () => ({ browseLibrary: vi.fn(), sampleLibrary: vi.fn(), importLibrary: vi.fn() }))

const scope = { pack_slug: 'shop', version_id: 'v2' }
const library: ContractLibrary = {
  services: ['shop.json', 'stock.json'].map(name => ({
    name, operations: 2, fields: 8, inputs: 1, methods: { GET: 2 }, quarantine: 0, digest: name,
  })),
  journeys: [{ label: '商品清单', services: ['shop.json', 'stock.json'], support: 3, active: ['name'], candidates: ['name', 'title'], witnesses: ['展示状态'] }],
  references: [{ service: 'other', method: '?', path: '/list', source: 'client' }],
  generation: 3, primary: 'shop.json', eligible: ['/items', '/details'],
  links: [{
    id: 'sku', title: '商品', root: '/items', lookup: '/details', foreign: 'skuId', param: 'id',
    support: 5, identity: 'skuId', owner: 'id', verified_runs: 1, conflicts: 0, blocked: 0,
    fields: [{ field: 'name', reference: 'main.name' }], active: 1,
  }],
}

function show() {
  vi.mocked(browseLibrary).mockResolvedValue({ total: 1, items: [{
    method: 'GET', path: '/check', request_fields: [], candidate_inputs: [{
      parameter: 'skuId', count: 3, ambiguous: false, meaning: '商品编号',
      examples: [{ service: 'shop.json', path: '/items', field: 'data[].skuId' }],
    }],
  }] })
  const reload = vi.fn()
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ServiceLibrary scope={scope} library={library} reload={reload} />
  </QueryClientProvider>)
  fireEvent.click(screen.getByText(/服务契约与自主学习/))
  return reload
}

afterEach(() => { cleanup(); vi.clearAllMocks(); permissions.review = true })

it('keeps secondary service hints searchable without granting sample access', async () => {
  permissions.review = false
  show()
  expect(screen.queryByLabelText('服务契约文件')).toBeNull()
  expect(screen.queryByText('授权只读采样与关系发现')).toBeNull()
  fireEvent.change(screen.getByLabelText('浏览服务'), { target: { value: 'stock.json' } })
  fireEvent.change(screen.getByLabelText('搜索接口和字段'), { target: { value: '商品编号' } })
  fireEvent.click(screen.getByText('查询契约'))
  expect(await screen.findByText(/3 个同名同类型候选字段/)).toBeTruthy()
  expect(screen.getByText(/仅索引/)).toBeTruthy()
  expect(browseLibrary).toHaveBeenCalledWith({ ...scope, service: 'stock.json', offset: 0, query: '商品编号' })
  fireEvent.click(screen.getByText(/契约外线索 · 1 条/))
  expect(screen.getByText(/客户端引用 · other/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('搜索契约外线索'), { target: { value: 'unknown' } })
  expect(screen.queryByText(/客户端引用 · other/)).toBeNull()
  expect(sampleLibrary).not.toHaveBeenCalled()
})

it('explicitly authorizes a batch, retains existing links and confirms revocation', async () => {
  vi.mocked(sampleLibrary).mockResolvedValue(library)
  const reload = show()
  fireEvent.click(screen.getByText('授权只读采样与关系发现'))
  fireEvent.click(screen.getByLabelText('/items'))
  fireEvent.click(screen.getByText(/开始学习/))
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
  expect(sampleLibrary).toHaveBeenCalledWith({ ...scope, paths: ['/items'], generation: 3, extend: true })
  fireEvent.click(screen.getByText('撤销采样关系'))
  expect(sampleLibrary).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('确认撤销全部采样关系'))
  await waitFor(() => expect(sampleLibrary).toHaveBeenCalledWith({ ...scope, paths: [], generation: 3, extend: false }))
})

it('explains cross-service scope, independent evidence and outstanding candidates', async () => {
  show()
  expect(screen.getByText('商品清单 · 3 个独立对象')).toBeTruthy()
  expect(screen.getByText(/关联服务检查 · 展示状态/)).toBeTruthy()
  expect(screen.getByText(/复用字段 · name.*待验证 · title/)).toBeTruthy()
  expect(await screen.findByText(/3 个同名同类型候选字段/)).toBeTruthy()
  expect(sampleLibrary).not.toHaveBeenCalled()
})
