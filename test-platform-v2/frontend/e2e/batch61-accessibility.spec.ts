import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'mobile', width: 390, height: 844 },
] as const

// Wait for the final route, not a transient heading painted by the legacy layout.
const automation = { destination: '/v3/automations', heading: /^自动化用例库/ }
const ledger = { destination: '/v3/releases', heading: /^版本验收档案/ }
const SURFACES = [
  { path: '/login', destination: '/login', heading: /^AIQE 测试平台$/ },
  { path: '/apitest', ...automation }, { path: '/uitest', ...automation },
  { path: '/tasks', destination: '/v3/workspace', heading: /^今天要测试什么/ },
  { path: '/reports', ...ledger }, { path: '/defect', ...ledger },
  { path: '/schedule', ...automation }, { path: '/release-bundles', ...ledger },
  { path: '/knowledge', destination: '/v3/knowledge', heading: /^项目知识库/ },
  { path: '/project-setup', destination: '/v3/version', heading: /^版本验收工作台/ },
]

const auth = {
  user: { id: 61, username: 'a11y-admin', nickname: 'A11y Admin', email: '' },
  projects: [{ id: 61, code: 'batch61', name: 'Batch 61 A11y 项目' }],
  permissions: ['*'], currentProjectId: 61, mustChangePassword: false, projectThemeMap: {},
}
const pack = {
  slug: 'demo-webapp', display_name: '多端资讯', platforms: ['web', 'h5'],
  environments: { test: { name: 'test' } }, suites: [], sources: { business_rules: [], knowledge_docs: [] },
}
const rule = {
  title: '资讯跨端同步', rule_key: 'news', identity: 'news_id', subject_label: '资讯',
  aliases: ['资讯跨端同步'], applies: { site: '已勾选' },
  sources: [
    { name: 'main', path: '/articles/{news_id}', channel: 'api' },
    { name: 'desktop', path: '/news', channel: 'web', joins: { news_id: 'main.news_id' } },
    { name: 'mobile', path: '/news', channel: 'h5', joins: { news_id: 'main.news_id' } },
  ],
  checks: ['desktop', 'mobile'].map(source => ({
    id: 'hidden_' + source, label: (source === 'desktop' ? 'PC' : 'H5') + ' 首屏', kind: 'eq',
    source, field: 'visible', expected: false,
  })),
}
const version = { id: 'v1', version_code: '1.0', title: '资讯', status: 'TESTING', pack_slug: pack.slug, fed_back_count: 0 }
const defect = {
  fingerprint: 'test-news-run', title: '球类不符 · 上线网站已勾选 · PC 首屏误展示', severity: 'P1', status: 'OPEN',
  first_version_id: 'v1', last_version_id: 'v1', business_retest: { run_id: 'run-news', check_id: 'hidden_desktop' },
}

async function installFixture(page: Page, login: boolean) {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  if (!login) await page.addInitScript(state => {
    localStorage.setItem('aiqe-auth', JSON.stringify({ state, version: 0 }))
  }, auth)
  await page.route('**/api/v1/**', route => {
    const req = route.request()
    const path = new URL(req.url()).pathname.replace(/^\/api\/v1/, '')
    const replies: Record<string, unknown> = {
      '/auth/me': { ...auth, current_project_id: 61 },
      '/qa-agent/business/access': { user_id: 61, project_id: 61, execute: true, review: true, onboard: true, private_targets: true },
      '/qa-agent/packs': [pack], ['/qa-agent/packs/' + pack.slug]: pack, '/environments': [],
      '/qa-agent/versions': { total: 2, items: [version, { ...version, id: 'v0', version_code: '0.9' }] },
      '/qa-agent/defect-ledger': { total: 1, items: [defect] },
      '/qa-agent/devices': { devices: [] }, '/qa-agent/v2/runs': { items: [] },
      '/qa-agent/business/workspace': {
        revisions: [{ id: 'rule1', status: 'approved', definition: rule, provenance: { origin: 'manual' },
          title: rule.title, rule_key: rule.rule_key, edge_ids: [1, 2] }],
        impacts: {}, signals: [], endpoints: [], documents: [], roles: [],
      },
      '/qa-agent/business/preview': { business_binding: {
        ...rule, subject: 'S-1', revision: 'rule1', edge_ids: [1, 2], digest: 'abcdef', matched_aliases: rule.aliases,
      } },
    }
    const data = path.endsWith('/eval-revisions/latest') ? null
      : path.endsWith('/readiness') ? {
        version_id: 'v1', pack_slug: pack.slug, version_code: '1.0', version_status: 'TESTING',
        can_go: false, can_conditional_go: false, recommended_verdict: 'NO_GO',
        blocking_gates: [{ code: 'OPEN_DEFECT', message: '存在待复核的业务反例' }],
      } : replies[path] ?? []
    return route.fulfill({ json: { code: 0, msg: 'ok', data } })
  })
}

async function audit(page: Page) {
  const widths = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll('main')]
    .map(el => ({ area: el.tagName, overflow: el.scrollWidth - el.clientWidth })).filter(w => w.overflow > 1))
  expect(widths, 'document and workspace fit in the viewport').toEqual([])
  const axe = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze()
  expect(axe.violations.map(({ id, nodes }) => ({ id, targets: nodes.map(node => node.target) }))).toEqual([])
}

test.describe('Batch 61 keyboard, responsive and axe baseline', () => {
  for (const surface of SURFACES) {
    for (const viewport of VIEWPORTS) {
      test(surface.path + ' ' + viewport.name, async ({ page }) => {
        const errors: string[] = []
        page.on('pageerror', error => errors.push(error.message))
        await installFixture(page, surface.path === '/login')
        await page.setViewportSize(viewport)
        await page.goto(surface.path)
        await expect(page).toHaveURL(new RegExp(surface.destination + '$'))
        await expect(page.getByRole('heading', { level: 1, name: surface.heading })).toBeVisible()
        await page.keyboard.press('Tab')
        await expect(page.locator(':focus')).toHaveAccessibleName(/\S/)
        if (surface.path === '/tasks') {
          const prompt = page.getByLabel('输入自然语言测试目标')
          await prompt.fill('核对 S-1 资讯跨端同步')
          await expect(page.getByRole('button', { name: 'PC', exact: true })).toHaveAttribute('aria-pressed', 'true')
          const mobile = page.getByRole('button', { name: 'H5', exact: true })
          await mobile.click()
          await expect(mobile).toHaveAttribute('aria-pressed', 'true')
          await page.getByText('预览业务检查', { exact: true }).click()
          await page.getByText('查看 3 个来源和 2 条断言').click()
          for (const label of ['PC 首屏', 'H5 首屏']) await expect(page.getByText(label, { exact: true })).toBeVisible()
          await expect(page.getByText('关系编号 1、2', { exact: false })).toBeVisible()
          if (viewport.width < 960) {
            const open = page.getByRole('button', { name: '展开侧栏' })
            await open.focus()
            await page.keyboard.press('Enter')
            const dialog = page.getByRole('dialog', { name: '项目与导航' })
            await expect(dialog).toBeVisible()
            await audit(page)
            const versions = dialog.getByLabel('切换测试版本')
            await versions.selectOption('v0')
            await expect(versions).toHaveValue('v0')
            await page.keyboard.press('Escape')
            await expect(dialog).toBeHidden()
            await expect(open).toBeFocused()
            await expect(page.getByText('查看 3 个来源和 2 条断言')).toHaveCount(0)
          }
        } else if (surface.destination === ledger.destination) {
          await expect(page.getByText(defect.title)).toBeVisible()
          await expect(page.getByRole('link', { name: 'run-news' })).toBeVisible()
          await expect(page.getByRole('button', { name: '按当前规则复测原对象' })).toBeVisible()
        } else if (surface.path === '/project-setup') {
          await expect(page.getByText(/存在待复核的业务反例/).first()).toBeVisible()
        } else if (surface.path === '/knowledge') {
          await expect(page.getByRole('heading', { name: '业务关系与持续学习' })).toBeVisible()
          await page.getByText('复核 3 个数据来源和 2 条断言').click()
          await expect(page.getByText('H5 首屏', { exact: true })).toBeVisible()
        }
        await audit(page)
        expect(errors).toEqual([])
      })
    }
  }
})
