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
  discovery: {
    streams: 1, sandbox: ['下单'], scenarios: ['发放失败后补偿'],
    corrections: [{ label: '库存', revision: 0, suspended: false, recovery: true, repeat: 2, code: '400', errors: ['StateException'] },
      { label: '会员', revision: 1, suspended: true, recovery: false, repeat: 0, errors: [] }],
    hints: 3, faults: 1, rejected: 2, reads: ['订单列表'],
    candidates: [{ name: '下单', targets: ['订单列表'], outcomes: ['NoStock'] }],
    learned: [{ label: '订单列表', patterns: ['items · 完整集合'], confirmed: true }],
    machines: [
      { name: '发货', states: ['待处理', '在途', '签收'], support: 3, confirmed: true, conflict: false },
      { name: '退款', states: ['申请', '拒绝'], support: 2, confirmed: false, conflict: true },
    ],
  },
  flow_candidates: [{ service: 'demo.json', method: 'POST', listing: '/list_keep_book', action: '/keep', kind: 'book',
      parameters: ['kind', 'itemId'], state: 'data.stage', match: { root: '/books', detail: '/lookup', source_key: 'bookId', listing_key: 'id' }, ambiguous: false }],
    journeys: [{ label: '文章收藏', last_code: '400', query_only: true, discovered: true, listing: '/articles', support: 0 },
      { label: '商品清单', transitions: 3, confirmed: true, neighbors: ['标签清单'], services: ['shop.json', 'stock.json'], support: 3, active: ['name'], candidates: ['name', 'title'], witnesses: ['展示状态'] }],
  references: [{ service: 'other', method: '?', path: '/list', source: 'client' }],
  generation: 3, primary: 'shop.json', eligible: ['/items', '/details'],
  links: [{
    id: 'sku', title: '商品', root: '/items', lookup: '/details', foreign: 'skuId', param: 'id',
    support: 5, identity: 'skuId', owner: 'id', verified_runs: 1, conflicts: 0, blocked: 0,
    fields: [{ field: 'name', reference: 'main.name' }], active: 1,
  }],
}

it('distinguishes static candidates, readback and conflicting traces', async () => {
  show()
  expect(await screen.findByText(/只读核对下单关联流程/)).toBeTruthy()
  expect(screen.getByText(/实测结构 · 已启用复查/)).toBeTruthy()
  expect(screen.getByText(/请复盘发货从待处理到签收/)).toBeTruthy()
  expect(screen.getByText(/退款 · 转换冲突/)).toBeTruthy()
  expect(screen.queryByText(/请复盘退款/)).toBeNull()
})

it('separates matched logs, suspended relationships and local transactions', async () => {
  show()
  expect(await screen.findByText(/已匹配失败请求日志 · StateException/)).toBeTruthy()
  expect(screen.getByText(/已增加身份对照/)).toBeTruthy()
  expect(screen.getByText(/旧结构已暂停/)).toBeTruthy()
  expect(screen.getByText(/已校正响应结构 1 次/)).toBeTruthy()
  expect(screen.getByText(/请在交易沙箱验证下单发放失败后补偿/)).toBeTruthy()
  expect(screen.getByText(/不向交易服务发送请求/)).toBeTruthy()
})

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
  fireEvent.click(screen.getByText(/自动发现的流程候选/))
  expect(screen.getByText(/bookId → id/)).toBeTruthy()
  expect(screen.getByText(/上次业务状态 400/)).toBeTruthy()
  expect(screen.getByText(/已验证并复用.*未加入 → 已加入 → 已恢复/)).toBeTruthy()
  expect(screen.getByText(/自动复查.*标签清单/)).toBeTruthy()
  expect(screen.getByText(/契约自动发现 · 仅查询/)).toBeTruthy()
  expect(screen.queryByText(/文章收藏，写入/)).toBeNull()
  expect(screen.getByText('商品清单 · 3 个独立对象')).toBeTruthy()
  expect(screen.getByText(/关联服务检查 · 展示状态/)).toBeTruthy()
  expect(screen.getByText(/复用字段 · name.*待验证 · title/)).toBeTruthy()
  expect(await screen.findByText(/3 个同名同类型候选字段/)).toBeTruthy()
  expect(sampleLibrary).not.toHaveBeenCalled()
})
