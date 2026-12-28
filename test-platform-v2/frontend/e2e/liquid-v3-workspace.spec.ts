import { expect, test } from '@playwright/test'

/**
 * Apple Liquid Glass v3 Workspace End-to-End Regression Spec
 *
 * Verifies the complete production bundle end-to-end:
 * 1. Strict 2-theme toggle (daylight-glass <-> midnight-glass)
 * 2. Version Testing Workspace (prod dual-mode switch + persistence banner)
 * 3. All 4 TopDock destinations (版本测试 / 项目知识库 / 自动化用例 / 版本档案)
 * 4. Cross-version 3-column defect ledger (VERIFIED_FIXED / STILL_REPRODUCIBLE / NEW_DEFECT)
 * 5. Legacy deleted routes cleanly redirect to /v3/* without 404
 */

test.describe('Liquid Glass v3 Senior QA Workspace', () => {
  const unmatched = new Set<string>()
  test.afterEach(() => {
    expect([...unmatched], 'Every workspace fixture request must be isolated from the host API').toEqual([])
  })

  test.beforeEach(async ({ page }) => {
    unmatched.clear()
    // The preview may inherit a proxy to a running backend. Any missing
    // fixture should fail here, without sending the browser to another API.
    await page.route('**/api/**', route => {
      const req = route.request()
      unmatched.add(req.method() + ' ' + new URL(req.url()).pathname)
      return route.fulfill({ status: 501, json: { code: 501, msg: 'Missing test fixture' } })
    })
    await page.route('**/api/v1/system/menus', route => route.fulfill({ json: { code: 0, data: [] } }))
    await page.route('**/api/v1/qa-agent/compiled**', route => route.fulfill({ json: { code: 0, data: [] } }))
    await page.route('**/api/v1/qa-agent/packs/demo-webapp/extensions', route =>
      route.fulfill({ json: { code: 0, data: {
        pack_slug: 'demo-webapp', extra_systems: {}, custom_probes: [], cross_checks: [],
      } } }),
    )
    await page.route('**/api/v1/qa-agent/knowledge/effective**', route =>
      route.fulfill({ json: { code: 0, data: { items: [
        { id: 'r-1', title: '切换账号后清除上一个账号的草稿', detail: '校验范围为当前配置包', source: 'pack_baseline' },
      ] } } }),
    )
    await page.addInitScript(() => {
      localStorage.setItem(
        'aiqe-auth',
        JSON.stringify({
          state: {
            user: { id: 1, username: 'qa.lead', nickname: 'Senior QA', email: 'qa@example.com' },
            projects: [{ id: 1, code: 'DEMO', name: 'Demo Project' }],
            permissions: ['*'],
            currentProjectId: 1,
            mustChangePassword: false,
            projectThemeMap: {},
          },
          version: 0,
        }),
      )
    })

    await page.route('**/api/v1/auth/me', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            user: { id: 1, username: 'qa.lead', nickname: 'Senior QA', email: 'qa@example.com' },
            projects: [{ id: 1, code: 'DEMO', name: 'Demo Project' }],
            permissions: ['*'],
            current_project_id: 1,
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/business/access', route =>
      route.fulfill({ json: { code: 0, data: {
        user_id: 1, project_id: 1, execute: true, review: true, onboard: true, private_targets: true,
      } } }))
    await page.route('**/api/v1/qa-agent/packs', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: [{ slug: 'demo-webapp', display_name: 'Demo WebApp', suites_count: 1 }],
        },
      }),
    )

    let prodWriteMode = 'STRICT_READONLY'
    await page.route('**/api/v1/environments**', (route) => {
      if (route.request().method() === 'PUT') {
        const body = route.request().postDataJSON() as Record<string, unknown>
        if (typeof body.prod_write_mode === 'string') prodWriteMode = body.prod_write_mode
        return route.fulfill({
          json: {
            code: 0,
            data: { id: 2, name: 'Prod 生产环境', env_type: 'prod', is_production: true, prod_write_mode: prodWriteMode },
          },
        })
      }
      return route.fulfill({
        json: {
          code: 0,
          data: [
            { id: 1, name: 'Test 测试环境', env_type: 'test', base_url: 'https://test.example.org', is_production: false, prod_write_mode: 'STRICT_READONLY' },
            { id: 2, name: 'Prod 生产环境', env_type: 'prod', base_url: 'https://www.example.org', is_production: true, prod_write_mode: prodWriteMode },
          ],
        },
      })
    })

    await page.route('**/api/v1/qa-agent/versions**', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            total: 1,
            items: [
              {
                id: 'ver-e2e-2',
                project_id: 1,
                version_code: 'v3.0.0',
                title: 'Liquid Glass 验收版',
                pack_slug: 'demo-webapp',
                status: 'TESTING',
                signed_by: null,
                signed_at: null,
                sign_note: '',
                waiver: {},
                fed_back_count: 1,
                created_at: null,
                updated_at: null,
              },
            ],
          },
        },
      }),
    )

    // Register more specific routes AFTER versions** (Playwright matches routes in LIFO order)
    await page.route('**/api/v1/qa-agent/versions/*/readiness', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            version_id: 'ver-e2e-2',
            version_code: 'v3.0.0',
            pack_slug: 'demo-webapp',
            version_status: 'TESTING',
            requirements: { total: 2, covered: 2, coverage_rate: 1, ready_count: 1, in_dev_count: 1, blocked_count: 0 },
            review: { has_revision: true, revision_id: 'rev-1', revision_no: 1, review_status: 'REVIEWED_FROZEN', reviewed_by: 'qa.lead', reviewed_at: null, review_note: '' },
            execution: { total_active: 2, executed_count: 2, auto_count: 1, manual_count: 1, pass_count: 1, manual_pass_count: 1, fail_count: 0, manual_fail_count: 0, pending_backend_count: 0, blocked_count: 0, not_run_count: 0, stale_count: 0, pass_rate: 1, p0_total: 1, p0_passed: 1, p0_completion_rate: 1, trace_steps_count: 2, rounds_summary: [] },
            defects: { open_p0: 0, open_p1: 0, open_p2: 0, total_open: 0, fixed_count: 1 },
            canary: { residue_detected: false },
            stages: [
              { key: 'requirements', label: '需求拆解', status: 'DONE' },
              { key: 'review', label: '评测评审', status: 'DONE' },
              { key: 'execution', label: '执行取证', status: 'DONE' },
              { key: 'defects', label: '缺陷收敛', status: 'DONE' },
              { key: 'signoff', label: '门禁签发', status: 'IN_PROGRESS' },
            ],
            blocking_gates: [],
            can_go: true,
            can_conditional_go: true,
            recommended_verdict: 'GO',
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/versions/*/acceptance-report', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            version: { id: 'ver-e2e-2', version_code: 'v3.0.0', title: 'Liquid Glass 验收版', pack_slug: 'demo-webapp', status: 'TESTING', signed_by: null, signed_at: null, sign_note: '', waiver: {}, fed_back_count: 1, created_at: null, updated_at: null },
            readiness: null,
            cases_matrix: [],
            defects: [],
            knowledge_feedback: [],
            generated_at: '2026-12-24T00:00:00Z',
            report_digest: 'a'.repeat(64),
            markdown: '# 版本验收交付报告：v3.0.0\n- 门禁建议：GO',
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/playbooks**', (route) =>
      route.fulfill({ json: { code: 0, data: { total: 0, items: [] } } }),
    )

    await page.route('**/api/v1/qa-agent/eval-revisions/latest**', (route) =>
      route.fulfill({ json: { code: 0, data: null } }),
    )

    await page.route('**/api/v1/qa-agent/orchestrate/sessions**', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: { total: 1, items: [{ session_id: 'orch-e2e-1', state: 'REPORT' }] },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/orchestrate/orch-e2e-1/trace', (route) =>
      route.fulfill({ json: { code: 0, data: { session_id: 'orch-e2e-1', total_steps: 0, steps: [] } } }),
    )

    await page.route('**/api/v1/qa-agent/orchestrate/orch-e2e-1/repro-pack', (route) =>
      route.fulfill({ json: { code: 0, data: {} } }),
    )

    await page.route('**/api/v1/qa-agent/orchestrate/orch-e2e-1/release-decision', (route) =>
      route.fulfill({ json: { code: 0, data: { release_verdict: 'GO' } } }),
    )

    await page.route('**/api/v1/qa-agent/orchestrate/orch-e2e-1/feedback-candidates', (route) =>
      route.fulfill({ json: { code: 0, data: { session_id: 'orch-e2e-1', pack_slug: 'demo-webapp', total: 0, items: [] } } }),
    )

    await page.route('**/api/v1/qa-agent/knowledge-feedback**', (route) =>
      route.fulfill({ json: { code: 0, data: { total: 0, items: [] } } }),
    )

    await page.route('**/api/v1/qa-agent/orchestrate/heal-proposals**', (route) =>
      route.fulfill({ json: { code: 0, data: { total: 0, items: [] } } }),
    )

    await page.route('**/api/v1/qa-agent/defect-ledger**', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            total: 3,
            items: [
              { fingerprint: 'fp-1111', severity: 'P0', status: 'VERIFIED_FIXED', title: '越权已修复', root_cause: '', fix_suggestion: '', first_version_id: 'ver-e2e-1', last_version_id: 'ver-e2e-2' },
              { fingerprint: 'fp-2222', severity: 'P1', status: 'OPEN', title: '历史遗留缺 ETag', root_cause: '缺乐观锁', fix_suggestion: '增加 If-Match', first_version_id: 'ver-e2e-1', last_version_id: 'ver-e2e-2' },
              { fingerprint: 'fp-3333', severity: 'P0', status: 'OPEN', title: '本轮新发窄屏溢出', root_cause: '宽度溢出', fix_suggestion: '增加截断', first_version_id: 'ver-e2e-2', last_version_id: 'ver-e2e-2' },
            ],
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/packs/demo-webapp/automation-prefs', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            pack_slug: 'demo-webapp',
            required_suite_ids: [],
            alert_channel: 'webhook',
            alert_webhook: '',
            notify_on_fail_only: true,
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/packs/demo-webapp', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            slug: 'demo-webapp',
            display_name: 'Demo WebApp',
            suites: [],
            sources: { business_rules: [], knowledge_docs: [], openapi_files: [], swagger_urls: [], lanhu_project: '' },
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/generated-cases**', (route) =>
      route.fulfill({ json: { code: 0, data: [] } }),
    )

    await page.route('**/api/v1/qa-agent/schedules**', (route) =>
      route.fulfill({ json: { code: 0, data: [] } }),
    )

    await page.route('**/api/v1/qa-agent/health-summary**', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            environment: 'test',
            target_url: 'https://test.example.org',
            env_status: 'healthy',
            env_latency_ms: 90,
            online_devices: 1,
            llm_ready: true,
            vlm_ready: true,
            model_name: 'gemini-2.5-pro',
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/devices**', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            desktop_client: { device_id: 'desktop_chromium', platform: 'desktop', model: 'Chromium', status: 'ready' },
            devices: [],
            summary: { total: 0, ready: 0, android: 0, ios: 0 },
          },
        },
      }),
    )

    await page.route('**/api/v1/qa-agent/v2/runs**', (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: { total: 0, items: [] },
        },
      }),
    )
  })

  test('toggles 2-theme Liquid Glass, navigates all 4 destinations, switches prod dual-mode, and redirects legacy routes', async ({
    page,
  }) => {
    await page.goto('/v3/workspace')
    await expect(page.getByText('今天要测试什么？')).toBeVisible()
    await expect(page.getByRole('button', { name: '新建测试' })).toBeVisible()

    await page.goto('/v3/version')

    await expect(page.getByText('结构化需求评测集审阅')).toBeVisible()
    await expect(page.getByText('版本交付证明流水线')).toBeVisible()
    await expect(page.getByText('门禁建议：GO')).toBeVisible()

    // Open Acceptance Report preview modal
    await page.getByRole('button', { name: '验收报告预览 / 导出' }).click()
    await expect(page.getByText('版本验收交付报告：v3.0.0')).toBeVisible()
    await page.getByRole('button', { name: '关闭' }).click()

    // Strict 2-theme toggle: Daylight Glass <-> Midnight Glass
    const themeBtn = page.getByLabel('切换液态玻璃主题')
    await expect(themeBtn).toBeVisible()
    await themeBtn.click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'midnight-glass')
    await expect(page.locator('#liquid-app')).toHaveClass(/glass-dark/)
    await themeBtn.click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'daylight-glass')
    await expect(page.locator('#liquid-app')).toHaveClass(/glass-light/)

    // Switch to Prod environment & verify dual-mode banner
    await page.getByLabel('切换目标环境').selectOption('prod')
    await expect(page.getByText(/生产严格只读保护模式/)).toBeVisible()
    await page.getByLabel('生产双档模式切换').selectOption('CONTROLLED_CANARY')
    await expect(page.getByText(/生产受控金丝雀写模式/)).toBeVisible()

    // Navigate through all 3 memory/archive destinations via TopDock
    await page.getByRole('button', { name: '项目知识库' }).click()
    await expect(page.getByText('项目知识库（业务规则 · 勘探索引 · 元素自愈审批）')).toBeVisible()

    await expect(page.getByText('切换账号后清除上一个账号的草稿')).toBeVisible()
    await page.getByRole('button', { name: '自动化用例' }).click()
    await expect(page.getByText('自动化用例库（自然语言生成 · 断言微调 · 单步试跑 · 定时巡检）')).toBeVisible()

    await page.getByRole('button', { name: '版本档案' }).click()
    await expect(page.getByText('版本验收档案 & 跨版本缺陷质量账本')).toBeVisible()
    await expect(page.getByText('越权已修复')).toBeVisible()
    await expect(page.getByText('历史遗留缺 ETag')).toBeVisible()
    await expect(page.getByText('本轮新发窄屏溢出')).toBeVisible()

    // Verify deleted legacy routes cleanly redirect to /v3/*
    await page.goto('/schedule')
    await expect(page).toHaveURL(/\/v3\/automations$/)
    await page.goto('/defect')
    await expect(page).toHaveURL(/\/v3\/releases$/)
    await page.goto('/environment')
    await expect(page).toHaveURL(/\/v3\/version$/)
  })
})
