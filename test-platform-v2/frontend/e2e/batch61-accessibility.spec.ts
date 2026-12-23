import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page, type Route } from '@playwright/test'

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'mobile', width: 390, height: 844 },
] as const

const SURFACES = [
  { path: '/login', heading: 'CamelTv 测试平台', authenticated: false },
  // Keep each legacy bookmark under test, including the actual destination in the current router.
  { path: '/apitest', destination: '/assets', heading: '测试资产库与 AI 用例编译工坊', authenticated: true },
  { path: '/uitest', destination: '/assets', heading: '测试资产库与 AI 用例编译工坊', authenticated: true },
  { path: '/tasks', heading: '任务中心 · 资深测试 AI Agent', authenticated: true },
  { path: '/reports', heading: '报告与缺陷工作台', authenticated: true },
  { path: '/defect', heading: '缺陷管理', authenticated: true },
  { path: '/schedule', heading: '定时任务', authenticated: true },
  { path: '/release-bundles', destination: '/reports', heading: '报告与缺陷工作台', authenticated: true },
] as const

const EMPTY_PAGE = { total: 0, page: 1, page_size: 20, items: [] }
const NEWS_SUITE = {
  suite_id: 'cross-end-sync', name: '资讯投放', environment: 'test', category: 'cross_end',
  risk_level: 'L0', tags: ['news'], step_count: 1, description: '按球类与上线网站检查',
}
const PACK = {
  slug: 'demo-webapp', display_name: 'Camel 体育', platforms: ['web'], environments: { test: {} },
  suites: [NEWS_SUITE], suite_count: 1, news_sites: [
    { site: 'g3_tv', label: '主站', node: 'camel', sports: ['football', 'basketball'], locale: 'en' },
    { site: 'bball1', label: 'bball.example.com', node: 'bball1', sports: ['basketball'], locale: 'en' },
  ],
}
const RUN = {
  id: 'test-news-run', project_id: 61, pack_slug: PACK.slug, suite_id: NEWS_SUITE.suite_id, suite_name: NEWS_SUITE.name,
  environment: 'test', mode: 'suite', risk_level: 'L0', approval_status: 'AUTO_APPROVED', status: 'COMPLETED',
  outcome: 'FAIL', total_cases: 1, passed_cases: 0, failed_cases: 1, blocked_cases: 0, artifacts: [],
  summary: { goal_suites: [NEWS_SUITE.suite_id], evidence_mode: 'replay' },
  cases: [{
    case_id: 'NEWS', kind: 'cross_end_check', platform: 'cross_end', outcome: 'FAIL', title: '资讯可见性',
    reasons: ['首屏混显'], artifact_ids: [], duration_ms: 1,
    detail: { target: { news_id: 'story', nodes: ['bball1', 'camel'], sport: 'basketball', clients: ['pc', 'h5'] } },
    assertions: [{
      kind: 'business_observation', path: 'PC', expected: '应隐藏', actual: '误展示', status: 'FAIL',
      scope: { site: 'g3_tv', node: 'camel', sport: 'football', phase: 'initial', sport_match: false, node_selected: true },
      ref: 'fixture-observation',
    }],
  }],
}

function ok(route: Route, data: unknown) {
  return route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ code: 0, msg: 'ok', data }),
  })
}

function responseFor(path: string) {
  if (path === '/qa-agent/packs') return [PACK]
  if (path.endsWith('/knowledge-overview')) return { knowledge_files: [], api_catalog_total: 1, business_rule_count: 1 }
  if (path === '/qa-agent/runs') return [RUN]
  if (path === '/qa-agent/runs/' + RUN.id) return RUN
  if (path === '/qa-agent/packs/' + PACK.slug) return {
    ...PACK, suite_details: { [NEWS_SUITE.suite_id]: { ...NEWS_SUITE, steps: [], yaml: '' } },
    sources: { business_rules: [], knowledge_docs: [] },
  }
  if (path === '/qa-agent/sources') return { endpoints: [], requirements: [], lanhu_jobs: [] }
  if (path === '/system/menus') return []
  if (path === '/apitest/services') return []
  if (path === '/apitest/endpoints') return EMPTY_PAGE
  if (path === '/ui-tests') return EMPTY_PAGE
  if (path === '/ui-tests/scripts') return { available_specs: [] }
  if (path === '/environments') return []
  // 平台简化批次：/reports* 与 /notify/channels 随报告中心/通知配置删除，mock 分支一并移除
  if (path === '/schedules') return EMPTY_PAGE
  if (path === '/test-plans') return EMPTY_PAGE
  if (path === '/defects') return EMPTY_PAGE
  if (path === '/release-bundles') return { ...EMPTY_PAGE, page_size: 200 }
  return []
}

async function installFixture(page: Page, authenticated: boolean) {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  if (authenticated) {
    await page.addInitScript(() => {
      localStorage.setItem('cameltv-auth', JSON.stringify({
        state: {
          user: { id: 61, username: 'a11y-admin', nickname: 'A11y Admin', email: '' },
          projects: [{ id: 61, code: 'batch61', name: 'Batch 61 A11y 项目' }],
          permissions: ['*'],
          currentProjectId: 61,
          mustChangePassword: false,
          projectThemeMap: {},
        },
        version: 0,
      }))
    })
  }
  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname.replace(/^\/api\/v1/, '')
    if (request.method() !== 'GET') return ok(route, null)
    return ok(route, responseFor(path))
  })
}

test.describe('Batch 61 keyboard, responsive and axe baseline', () => {
  for (const surface of SURFACES) {
    for (const viewport of VIEWPORTS) {
      test(`${surface.path} ${viewport.name}`, async ({ page }) => {
        await installFixture(page, surface.authenticated)
        await page.setViewportSize(viewport)
        await page.goto(surface.path)
        if ('destination' in surface) await expect(page).toHaveURL(new RegExp(surface.destination + '$'))
        await expect(page.getByRole('heading', { level: 1, name: surface.heading })).toBeVisible()
        if (surface.path === '/tasks') {
          const area = page.getByRole('region', { name: '多端核验' })
          await area.getByRole('button', { name: '资讯跨端同步' }).click()
          await area.getByLabel('资讯 ID').fill('story')
          await area.getByLabel(/bball.example.com · node bball1/).check()
          await expect(area.getByLabel(/主站 · node camel/)).toBeChecked()
          await expect(area.getByLabel('前端球类栏目')).toHaveValue('')
        }
        if (surface.path === '/reports' || surface.path === '/tasks') {
          const result = page.getByRole('region', { name: '核验结果' })
          for (const condition of ['球类不符', '上线网站已勾选', 'PC 首屏', '误展示']) {
            await expect(result.getByText(condition, { exact: true })).toBeVisible()
          }
        }

        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        )
        expect(overflow, 'global viewport overflow').toBeLessThanOrEqual(1)

        await page.keyboard.press('Tab')
        const focused = page.locator(':focus')
        await expect(focused).toHaveCount(1)
        await expect(focused).toHaveAccessibleName(/\S/)

        const axe = await new AxeBuilder({ page })
          .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
          .analyze()
        expect(axe.violations.map(({ id, nodes }) => ({
          id,
          targets: nodes.map((node) => node.target),
        }))).toEqual([])
      })
    }
  }
})
