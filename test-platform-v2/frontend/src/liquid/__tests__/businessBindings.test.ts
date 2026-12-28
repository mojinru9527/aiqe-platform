import { describe, expect, it } from 'vitest'
import type { Definition, Operation } from '../apiBusiness'
import { bindingIssues } from '../components/BusinessSources'
import { sourceFields } from '../components/BusinessFields'

describe('分组查询', () => {
  const operations: Operation[] = [{
    path: '/stock', params: [{ name: 'day', in: 'query', required: true }],
    fields: [{ path: 'groups[].items[].id', type: 'string' }],
  }]
  const draft: Definition = {
    rule_key: 'inventory', title: '盘点', subject_label: '商品', identity: 'id', aliases: ['盘点'], checks: [],
    sources: [{ name: 'main', path: '/stock', rows: 'groups[].items', collection: true }],
  }
  it('保留分组内的对象字段，同时检查日期是否来自已声明的查询参数', () => {
    const src = draft.sources[0]
    expect(sourceFields(src, operations)).toEqual(['id'])
    expect(bindingIssues(draft, operations)).toEqual(['main 缺少请求参数 day'])
    const fixed_query = { day: '20260101' }
    expect(bindingIssues({ ...draft, sources: [{ ...src, fixed_query }] }, operations)).toEqual([])
    for (const extra of [{ collection: false }, { bindings: { day: '$subject' } }, { fixed_query: { other: 'a' } }]) {
      expect(bindingIssues({ ...draft, sources: [{ ...src, fixed_query, ...extra }] }, operations).length).toBeGreaterThan(0)
    }
  })
})
