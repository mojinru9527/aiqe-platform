import { createHash } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'

const library = process.env.LIBRARY_URL
const token = process.env.QA_FIXTURE_READ
const admin = process.env.ADMIN_PASSWORD
const requirement = [
  '还书核销仅适用于归还状态为 RETURNED 的借阅单。须核对借阅单号和读者卡号，只统计 action=RETURN 的归还记录。',
  '归还额度必须一次恢复且总额等于原借阅额度，并在还书后 45 秒内完成。',
  '上架复核按同一借阅单、馆藏复本号和还书馆核对，馆藏状态 availability=AVAILABLE。',
].join('\n')

// This is a live test. Never record credentials in traces, screenshots or videos.
test.use({ trace: 'off', screenshot: 'off', video: 'off', viewport: { width: 1550, height: 1010 } })
test.skip(!library || !token || !admin, 'Requires a disposable AIQE database and the local lending fixture')

function ui(page: Page) {
  const label = (name: string) => page.getByLabel(name, { exact: true })
  const click = (text: string) => page.getByText(text, { exact: true }).first().click()
  async function post(suffix: string, action: () => Promise<void>) {
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname.endsWith(suffix)
        && r.request().method() === 'POST', { timeout: 60_000 }),
      action(),
    ])
    expect(response.ok(), suffix + ' HTTP ' + response.status()).toBeTruthy()
    const raw = await response.text()
    expect(raw.includes(token!), 'credential echoed by ' + suffix).toBe(false)
    return JSON.parse(raw).data
  }
  return { label, click, post }
}

async function onboard(page: Page, code: string) {
  const { label, click, post } = ui(page)
  await page.goto('/login')
  await page.locator('#username').fill('admin')
  await page.locator('#password').fill(admin!)
  const [login] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/auth/login')
      && r.request().method() === 'POST', { timeout: 30_000 }),
    page.locator('button[type=submit]').click(),
  ])
  expect(login.status(), 'Check BASE_URL, ALLOWED_ORIGINS and the test account').toBe(200)
  await page.waitForURL('**/v3/**', { timeout: 30_000 })
  await label('我的项目').click()
  await page.getByRole('button', { name: '新建项目', exact: true }).first().click()
  await label('项目编码').fill(code)
  await label('项目名称').fill('栖页图书馆')
  const project = await post('/projects', () => click('保存'))
  await page.locator('tr').filter({ hasText: code }).getByText('进入', { exact: true }).click()
  await page.waitForURL('**/v3/workspace')
  await page.goto('/v3/version')
  await label('切换项目配置包').waitFor()
  if (!await label('项目名称').isVisible()) await label('导入新项目').click()
  await label('项目名称').fill('栖页图书馆 · 借阅核销')
  await label('配置包标识').fill(code)
  await label('首个待测版本').fill('v1.0.0')
  await label('API Base URL').fill(library + '/v2')
  await label('Web PC 测试地址').fill(library!)
  await label('H5 移动端地址').fill(library + '/h5')
  await label('运营后台地址').fill(library + '/admin')
  await page.getByRole('checkbox', { name: /我有测试授权/ }).check()
  await label('只读 API 令牌').fill(token!)
  await click('下一步：自动勘探 / 导入资料')
  await page.getByRole('checkbox', { name: /启用无头浏览器/ }).check()
  const map = await post('/onboarding/discover', () => click('一键自动勘探环境'))
  expect(map.discovered_xhr_endpoints.length).toBeGreaterThan(0)
  await label('OpenAPI 文档地址').fill(library + '/openapi.json')
  await label('PRD 需求要点导入').fill(requirement)
  const docs = await post('/onboarding/import-doc', () => click('解析文档 / OpenAPI'))
  expect(docs.endpoints).toHaveLength(3)
  expect(docs.documents.length).toBeGreaterThanOrEqual(2)
  await click('下一步：AI 认知校对与一键体检')
  const ready = await post('/onboarding/preflight', () => click('立即运行一键体检'))
  expect(ready.ok).toBe(true)
  const saved = await post('/onboarding/complete', () => click('完成接入 · 进入版本测试工作台'))
  expect(saved.counts.endpoints).toBe(3)
  await expect(label('切换项目配置包')).toHaveValue(code)
  await expect(label('切换测试版本')).toHaveValue(saved.version.id)
  return { project: String(project.id), version: saved.version.id as string }
}

async function propose(page: Page) {
  const { label, click, post } = ui(page)
  await click('项目知识库')
  const initial = page.viewportSize()!
  for (const width of [320, 768]) {
    await page.setViewportSize({ width, height: 840 })
    await expect(page.getByText(/未配置对账模板/)).toBeVisible()
    await expect.poll(() => page.getByText(/未配置对账模板/).evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0)
  }
  await page.setViewportSize(initial)
  await page.getByRole('button', { name: '建立业务检查', exact: true }).click()
  await label('业务规则名称').fill('还书额度和上架核销')
  await label('业务对象').fill('借阅单')
  await label('编号前缀（可选）').fill('L-')
  await label('自然语言叫法').fill('还书核销、上架复核、还书有没有还对、书还了额度到账没')
  await page.getByText(/关联需求依据/).first().click()
  const docs = page.locator('details').filter({ hasText: '筛选已导入需求' }).first().getByRole('checkbox')
  await docs.first().waitFor()
  for (const box of await docs.all()) await box.check()
  await label('主对象详情接口').selectOption('/v2/loans/{loan_no}')
  const { draft } = await post('/business/suggest', () => click('生成检查草案'))
  expect(draft.sources).toHaveLength(3)
  expect(draft.checks).toHaveLength(4)
  expect(draft.sources[1]).toMatchObject({ next_cursor: 'next_cursor', filters: { action: 'RETURN' } })
  expect(draft.applies.status).toBe('RETURNED')
  await page.getByRole('checkbox', { name: /已逐项核对身份/ }).check()
  const candidate = await post('/business/proposals', () => click('提交待审规则'))
  expect(candidate.status).toBe('pending')
  return candidate.id
}

async function approve(page: Page, id: string, simulate: 'change' | 'alias' | false = false) {
  const { post } = ui(page)
  await page.getByRole('button', { name: /候选评审/ }).click()
  const row = page.locator('article').filter({ hasText: id.slice(0, 8) })
  const click = (title: string) => row.getByText(title, { exact: true }).click()
  if (simulate) {
    const diff = await post('/simulate', () => click('用历史证据试算候选'))
    expect(diff.historical_flipped).toBeGreaterThanOrEqual(1)
    if (simulate === 'alias') {
      expect(diff.flipped).toBe(0)
      await expect(row.getByText('候选与当前规则相比，判定变化 0 次。')).toBeVisible()
    } else {
      expect(diff.flipped).toBeGreaterThanOrEqual(1)
    }
  }
  await click('批准生效')
  const approved = await post('/review', () => click('确认批准生效'))
  expect(approved.status).toBe('approved')
  expect(approved.edge_ids).toHaveLength(3)
}

test('从空项目接入认证接口，生成业务关系，通过复核后的知识持续检验中文任务', async ({ page }) => {
  test.setTimeout(300_000)
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const { label, click, post } = ui(page)
  const code = 'circulation' + Date.now().toString(36)
  const { project, version: firstVersion } = await onboard(page, code)
  let version = firstVersion
  const headers = { 'X-Project-Id': project }
  const runs = '/api/v1/qa-agent/v2/runs/'
  const history = async (id: string) => {
    const response = await page.request.get(runs + id, { headers })
    expect(response.ok()).toBeTruthy()
    const text = await response.text()
    expect(text.includes(token!)).toBe(false)
    return JSON.parse(text).data
  }
  const finish = async (id: string, expected: string) => {
    await expect.poll(async () => (await history(id)).status, { timeout: 30_000 }).toMatch(/^(COMPLETED|FAILED|CANCELLED)$/)
    const result = await history(id)
    expect(result.status).toBe('COMPLETED')
    expect(result.report.learning.some((event: { kind: string }) => event.kind === 'error')).toBe(false)
    expect(result.session.events.at(-1)?.event_type).toBe('run_completed')
    expect(result.version_id).toBe(version)
    expect(result.report.release_verdict).toBe(expected)
    return result
  }
  const create = async (prompt: string) => {
    await page.goto('/v3/workspace')
    await expect(label('切换项目配置包')).toHaveValue(code)
    await expect(label('切换测试版本')).toHaveValue(version)
    await page.getByRole('button', { name: '新建测试' }).first().click()
    await label('输入自然语言测试目标').fill(prompt)
    return post('/v2/runs', () => label('发送测试目标').click())
  }
  const run = async (prompt: string, expected: string) => finish((await create(prompt)).run_id, expected)
  const first = await propose(page)
  await approve(page, first)
  const question = await create('请检查还书核销')
  expect(question.status).toBe('AWAITING_CLARIFICATION')
  await label('本次核验对象编号').fill('L-101')
  await post('/intervene', () => click('补充编号并执行'))
  const ok = await finish(question.run_id, 'GO')
  const proof = ok.report.sub_goal_results[0].evidence.business_result
  expect(proof.checks).toHaveLength(5)
  expect(proof.checks.every((r: { status: string; evidence: string }) => r.status === 'PASS' && r.evidence)).toBe(true)
  expect(proof.checks[1].excluded).toBe(2)
  const file = await page.request.get(runs + ok.run_id + '/artifacts/' + proof.artifact_id, { headers })
  expect(ok.artifacts.every((a: object) => !('path' in a))).toBe(true)
  const bytes = await file.body()
  expect(bytes.includes(token!)).toBe(false)
  expect(createHash('sha256').update(bytes).digest('hex')).toBe(ok.artifacts.find((a: { id: string }) => a.id === proof.artifact_id).sha256)
  await expect(page.getByLabel('业务证据')).toContainText('预期 0 至 45 秒')
  await expect(page.getByLabel('业务证据')).not.toContainText('seconds_lte')
  await label('继续追问或插话纠偏').fill('接着上一单再核对')
  const follow = await post('/v2/runs', () => label('发送指令').click())
  expect((await finish(follow.run_id, 'GO')).session.planning_provenance.business_binding.subject).toBe('L-101')
  for (const [id, expected] of [[103, 'NO_GO'], [104, 'NO_GO'], [105, 'NO_GO'], [106, 'NO_GO'],
    [107, 'GO'], [108, 'GO'], [109, 'NEEDS_INFO'], [114, 'NEEDS_INFO'], [115, 'NEEDS_INFO'], [116, 'NEEDS_INFO']] as const) {
    await run('只读检查 L-' + id + ' 还书有没有还对', expected)
    if (id === 109) {
      await expect(page.getByText('缺证 1 项', { exact: true }).first()).toBeVisible()
      await expect(page.getByText('失败 1 项', { exact: true })).toHaveCount(0)
    }
  }
  const boundary = '帮我看看 L-102 书还了额度到账没'
  const late = await run(boundary, 'NO_GO')
  await label('规则纠错').fill('还书时限改为46秒')
  const pending = await post('/correct', () => click('提交纠错'))
  expect(pending.status).toBe('pending')
  await run(boundary, 'NO_GO')
  await click('项目知识库')
  await approve(page, pending.id, 'change')
  await run(boundary, 'GO')
  expect((await history(late.run_id)).report.release_verdict).toBe('NO_GO')
  await click('版本档案')
  const basis = label('原要求被替代的依据')
  await basis.fill('读者服务规范第二版，时限已改为46秒')
  expect((await post('/accept-change', () => click('确认按需求变更归档'))).status).toBe('WAIVED')
  await expect(page.getByText('已按需求变更归档', { exact: true })).toBeVisible()
  const unknown = '请检查 L-101 核销还架'
  const unseen = await run(unknown, 'NEEDS_INFO')
  const learned = unseen.report.learning.find((r: { kind: string }) => r.kind === 'expression')
  expect(learned).toBeTruthy()
  await click('项目知识库')
  await approve(page, learned.id, 'alias')
  const published = await run(unknown, 'GO')
  await click('版本验收')
  await expect(label('选择测试版本')).toHaveValue(firstVersion)
  await label('自然语言测试指令').fill(unknown)
  const preview = await post('/business/preview', () => click('预览业务检查'))
  expect(preview.business_binding.revision).toBe(learned.id)
  const launched = await post('/v2/runs', () => click('在工作台执行测试'))
  await expect(page).toHaveURL(/\/v3\/workspace/)
  const rerun = await finish(launched.run_id, 'GO')
  expect(rerun.session.planning_provenance.business_binding.digest).toBe(preview.business_binding.digest)
  expect(rerun.session.planning_provenance.business_binding.digest).toBe(published.session.planning_provenance.business_binding.digest)
  await click('版本验收')
  await expect(label('切换持久化执行会话')).toHaveValue(launched.run_id)
  await label('补充反哺规则').fill('上一版本的草稿')
  await click('新建版本')
  await label('版本号').fill('v2.0.0')
  const next = await post('/qa-agent/versions', () => click('确认新建'))
  version = next.id
  await expect(label('切换测试版本')).toHaveValue(version)
  await expect(label('选择测试版本')).toHaveValue(version)
  await expect(label('切换持久化执行会话')).toHaveValue('')
  await expect(label('补充反哺规则')).toHaveValue('')
  await expect(page.getByText(/尚无白盒轨迹记录/)).toBeVisible()
  await expect(page.getByText('当前会话暂无自动提取条目。')).toBeVisible()
  await expect(page.getByText('一键反哺入库', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '一键反哺入库' })).toBeDisabled()
  await click('项目知识库')
  await expect(page.getByText('生效规则 0', { exact: true })).toBeVisible()
  await click('从其他版本引入')
  await page.getByRole('combobox', { name: '来源版本', exact: true }).selectOption(firstVersion, { timeout: 15_000 })
  const copied = await post('/inherit', () => click('引入并提交评审'))
  expect(copied.status).toBe('pending')
  expect(copied.provenance.source_revision).toBe(learned.id)
  await run(unknown, 'NEEDS_INFO')
  await click('项目知识库')
  await approve(page, copied.id)
  const reused = await run(unknown, 'GO')
  expect(reused.session.planning_provenance.business_binding.revision).toBe(copied.id)
  // Concurrent clients write evidence and learning into the same project and database.
  const parallel = await Promise.all([101, 103, 107, 104].map(async id => {
    const response = await page.request.post(runs.slice(0, -1), {
      headers: { ...headers, Origin: new URL(page.url()).origin },
      data: { pack_slug: code, version_id: version, environment: 'test', client_targets: ['desktop_chromium'],
        instruction: '请检查 L-' + id + ' 核销还架' },
    })
    expect(response.ok()).toBe(true)
    const runId = (await response.json()).data.run_id
    const valid = id === 101 || id === 107
    const snapshot = await finish(runId, valid ? 'GO' : 'NO_GO')
    expect(snapshot.report.learning[0].kind).toBe(valid ? 'verified' : 'counterexample')
    return runId
  }))
  expect(new Set(parallel).size).toBe(4)
  expect((await history(late.run_id)).report.release_verdict).toBe('NO_GO')
  expect(errors).toEqual([])
})
