import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import EvalWorkbenchPanel from '@/pages/qa-agent/EvalWorkbenchPanel'
import { LogoutEvidence, SwitchEvidence } from '@/pages/qa-agent/LogoutEvidence'
import MobileDeviceSelector from '@/pages/qa-agent/MobileDeviceSelector'
import BusinessKbPanel from '../components/BusinessKbPanel'
import KnowledgePatchTab from '../components/KnowledgePatchTab'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('@/api/client', () => ({ default: api }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => true }))

describe('评测与知识审核操作', () => {
  beforeEach(() => vi.resetAllMocks())

  it('单独呈现旧页签脱敏时间线，不渲染原始消息和设备明细', async () => {
    const clean = { late_panel: false }
    const device = {
      login_to_first_sample_ms: 16, sample_ms: [829, 'private-time', 2438],
      initial_exit: { reply_panel: true, reply_queue: false, draft: false },
      signed_out: [{ reply_panel: true }, { reply_panel: 'private-body' }, { reply_panel: true }],
      after_switch: [clean, clean, clean, { late_panel: true }, clean, clean],
      paired_samples: [clean, clean], post_exit_delivery: true, exposure: { paired_control: true },
      observations: { private: 'private-marker' }, model: 'private-name',
      old_tab_transport: { armed: true, prior_socket_hits: 0, new_socket_hits: 2 },
    }
    const detail = {
      id: 31, title: '旧会话复核', status: 'completed', release_verdict: 'NO_GO',
      items: [{ id: 7, eval_set_id: 31, title: '旧会话', execution_mode: 'care_evidence', item_code: 'EV-01',
        target_clients: ['desktop_chromium'], source_trace: { care_id: 'RBA-08' }, executable_spec: { case: 'RBA-08' },
        execution_summary: { records: [{ client: 'desktop_chromium', outcome: 'FAIL', device }] } }],
      ambiguities: [], exclusions: [], knowledge_patches: [], quality_breakdown: { blocked_dependencies: 0 },
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="demo-webapp" selectedClients={[]} />)
    const evidence = await screen.findByLabelText('退出和换号隐私证据')
    expect(evidence.textContent).toContain('P0 阻断')
    expect(evidence.textContent).not.toContain('private')
    expect(evidence.textContent).toContain('2438 ms')
    expect(evidence.textContent).toContain('退出前建立的连接 0')
    const rows = evidence.querySelectorAll('tbody')
    expect(rows[0].children).toHaveLength(4)
    expect(rows[1].children).toHaveLength(2)
    expect(rows[1].children[0].textContent).toContain('可见未见未见')
    expect(rows[1].children[1].textContent).toContain('未见未见未见')
  })

  it('换号对照区分实测零和未取证，不展示输入内容', () => {
    render(<SwitchEvidence device={{
      before_after_unread: [0, null], avatar_counts: [1, 0, 'private-url'],
      owner_copies: 1, switch_counts: { own: 1, nonempty: 1, content: 'private-text' },
      inbox_switch: { counter_probe: { scrolled: false } },
    }} />)
    const text = screen.getByLabelText('换号对照证据').textContent
    expect(text).toContain('发送前 0')
    expect(text).toContain('发送后 未取证')
    expect(text).toContain('原账号收到迟到回复 1 次')
    expect(text).toContain('输入框非空')
    expect(text).not.toContain('private')
  })

  it('未加载的旧页不能证明正文已经清空', () => {
    render(<LogoutEvidence failed={false} device={{ initial_exit: { loaded: false, reply_panel: false } }} />)
    const evidence = screen.getByLabelText('退出和换号隐私证据')
    expect(evidence.textContent).not.toContain('P0 阻断')
    expect(evidence.textContent).not.toContain('未见')
    expect(evidence.textContent).toContain('未取证')
  })

  it.each(['approve', 'reject', 'revoke', 'incomplete'])('只复核与终端和回执绑定的译文 %s', async action => {
    const approved = action === 'revoke'
    const record = {
      client: 'desktop_chromium', proof: 'f'.repeat(64), outcome: approved ? 'PASS' : 'BLOCKED',
      gap: approved ? undefined : 'NEEDS_REVIEW',
      assertions: [
        { check: '唯一实收', status: action === 'incomplete' ? 'BLOCKED' : 'PASS' },
        { check: '语义复核', status: approved ? 'PASS' : 'BLOCKED' },
      ],
      device: { semantic_assessment: { verdict: "MATCH", reasons: ["已核对否定语义"] }, language_review: { approved }, translation: {
        source: 'Match has stopped', targets: ['英语'], incoming: '比赛中断', preview: 'Try again',
        turns: [{ source: 'New question', target: '英语', draft: '请重试', received: ['New question', 'Retry'] }],
      } },
    }
    const detail = {
      id: 31, title: '译文复测', status: 'completed', release_verdict: 'NO_GO',
      items: [{ id: 7, eval_set_id: 31, title: '双语', execution_mode: 'care_evidence', item_code: 'EV-01',
        target_clients: ['desktop_chromium'], source_trace: { care_id: 'TR-01' }, executable_spec: { case: 'TR-01' },
        execution_summary: { records: [record] } }],
      ambiguities: [], exclusions: [], knowledge_patches: [], quality_breakdown: { blocked_dependencies: 0 },
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    api.post.mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="demo-webapp" selectedClients={[]} />)
    expect(await screen.findByText('Match has stopped')).toBeTruthy()
    expect(screen.getByText('New question')).toBeTruthy()
    expect(screen.getByText('已核对否定语义')).toBeTruthy()
    expect(screen.getByText('Agent 语义初判 · 符合基准')).toBeTruthy()
    if (action === 'incomplete') {
      expect(screen.queryByLabelText('双语复核依据')).toBeNull()
      return
    }
    const label = approved ? '撤回复核' : action === 'approve' ? '确认语义一致' : '判定语义错误'
    const submit = screen.getByText(label)
    fireEvent.click(submit)
    expect(api.post).not.toHaveBeenCalled()
    const note = '已核对否定和金额语义'
    fireEvent.change(screen.getByLabelText('双语复核依据'), { target: { value: note } })
    fireEvent.click(submit)
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/eval-sets/31/items/7/language-review',
      { proof: record.proof, client: record.client, decision: action, note }))
  })

  it('客服专项展示授权范围、复核焦点与边界证据', async () => {
    const detail = {
      id: 31, title: '客服复测', status: 'running', release_verdict: 'NO_GO',
      items: [{ id: 7, title: '账号字符边界', execution_mode: 'care_evidence', item_code: 'EV-01',
        target_clients: ['desktop_chromium'], source_trace: { care_id: 'ACC-03' },
        execution_summary: { records: [{ client: 'desktop_chromium', outcome: 'FAIL',
          device: { attempted: 65, retained: 64, warning: false } }] } }],
      ambiguities: [], exclusions: [], knowledge_patches: [], quality_breakdown: { blocked_dependencies: 0 },
      source_refs: { care: { smoke: true, scope: { activity: 'forms' }, rules: [],
        readiness: { 'ACC-03': { requires: '独立工作台' } }, regression_focus: { 'ACC-03': '超限明示' } } },
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="demo-webapp" selectedClients={[]} />)
    expect(await screen.findByText(/不发起人工咨询/)).toBeTruthy()
    expect(screen.getByText(/ACC-03 · 超限明示/)).toBeTruthy()
    expect(screen.getByText(/执行条件 · 独立工作台/)).toBeTruthy()
    expect(screen.getByText(/输入 65 字 · 保留 64 字/)).toBeTruthy()
  })

  it('展示策略依据、缺失输入与新增回归范围，向生成入口提交完整 SHA', async () => {
    const detail = {
      id: 3, title: '资讯', status: 'in_review', quality_score: 85, release_verdict: 'PENDING',
      items: [], ambiguities: [], exclusions: [], knowledge_patches: [],
      source_refs: { strategy: {
        git: { state: 'observed', files: [{}] }, api: { state: 'missing' },
        scanned: 3, history: [{ id: 1 }], order: ['EV-001'], topics: ['news'], skipped: [],
        risks: [{ item_code: 'EV-001', priority: 'P0', source: 'git', reason: '资讯变更',
          refs: ['News.tsx'], supports: [], clients: ['desktop_chromium'], expected: '逐端核对' }],
      } },
    }
    api.get.mockResolvedValue([])
    api.post.mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="demo-webapp" selectedClients={[]} />)
    fireEvent.change(screen.getByLabelText('需求描述'), { target: { value: '验证资讯功能' } })
    fireEvent.change(screen.getByLabelText('Git 基线提交'), { target: { value: 'a'.repeat(40) } })
    fireEvent.click(screen.getByText('生成评测集'))
    expect(api.post).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('Git 目标提交'), { target: { value: 'b'.repeat(40) } })
    fireEvent.click(screen.getByText('生成评测集'))
    expect(await screen.findByText('历史缺陷命中 1/3')).toBeTruthy()
    expect(screen.getByText('接口 未提供')).toBeTruthy()
    expect(screen.getByText(/News.tsx/)).toBeTruthy()
    expect(api.post.mock.calls[0][1]).toMatchObject({ git_base: 'a'.repeat(40), git_head: 'b'.repeat(40) })
  })

  it('设备发现返回空数组时仍可进入工作台并选择桌面端', async () => {
    api.get.mockResolvedValue([])
    render(<MobileDeviceSelector values={['desktop_chromium']} onChange={vi.fn()} />)
    await waitFor(() => expect((screen.getByText('刷新真机') as HTMLButtonElement).disabled).toBe(false))
    expect(screen.getByText('桌面浏览器 (Playwright)')).toBeTruthy()
  })

  it('仅人工项可回填，保存后刷新结论和备注', async () => {
    const manual = {
      id: 7, eval_set_id: 3, execution_mode: 'manual_only', item_code: 'EV-01',
      title: '比分', execution_outcome: 'NOT_RUN', target_clients: [],
    }
    const detail = {
      id: 3, title: '回归', status: 'running', release_verdict: 'BLOCKED',
      items: [manual, { ...manual, id: 8, item_code: 'EV-02', execution_mode: 'react_agent' }],
      ambiguities: [], exclusions: [], knowledge_patches: [],
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    api.post.mockResolvedValueOnce({
      ...detail, release_verdict: 'NO_GO',
      items: [{ ...manual, execution_outcome: 'FAIL', execution_summary: { note: '比分未刷新' } }],
    })
    render(<EvalWorkbenchPanel packSlug="sports" selectedClients={[]} />)
    fireEvent.click(await screen.findByText('回填人工结果'))
    fireEvent.click(screen.getByText('通过'))
    fireEvent.change(screen.getByLabelText('实测记录'), { target: { value: '界面显示比分1比0' } })
    expect(screen.getByLabelText('实际构建号')).toBeTruthy()
    expect(screen.getByLabelText('实测角色')).toBeTruthy()
    expect((screen.getByText('保存结果') as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('实测记录'), { target: { value: '' } })
    fireEvent.click(screen.getByText('失败'))
    expect((screen.getByText('保存结果') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByText('未执行')).toBeNull()
    fireEvent.change(screen.getByLabelText('实测记录'), { target: { value: '比分未刷新' } })
    fireEvent.click(screen.getByText('保存结果'))
    expect(await screen.findByText('实测记录：比分未刷新')).toBeTruthy()
    expect(screen.getByText('NO_GO')).toBeTruthy()
    expect(api.post).toHaveBeenCalledWith('/eval-sets/3/items/7/outcome', {
      outcome: 'FAIL', summary: { note: '比分未刷新' },
    })
  })

  it.each([[15, []], [95, ['AC-20']]])('质量门禁阻止冻结和派发 %s', async (score, missing) => {
    const detail = {
      id: 4, title: '核验', status: 'in_review', release_verdict: 'PENDING', quality_score: score,
      quality_breakdown: { missing_ac_ids: missing }, ambiguities: [], exclusions: [], knowledge_patches: [],
      items: [{ id: 8, eval_set_id: 4, title: '栏目', execution_mode: 'react_agent', target_clients: [] }],
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="sports" selectedClients={[]} />)
    expect((await screen.findByText('批准冻结并自动多端执行') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('转人工核验')).toBeTruthy()
    expect(screen.queryByText('回填人工结果')).toBeNull()
  })

  it('展示各端证据，P0 仅能提口径草案，复测不重复派发', async () => {
    const detail = {
      id: 4, title: '核验', status: 'completed', quality_score: 95, release_verdict: 'NO_GO',
      ambiguities: [], exclusions: [], knowledge_patches: [],
      items: [{ id: 8, eval_set_id: 4, title: '栏目', execution_mode: 'react_agent', target_clients: [],
        priority: 'P0', execution_outcome: 'FAIL', execution_summary: { records: [{
          client: 'android', outcome: 'BLOCKED', assertions: [{ check: '比对', status: 'BLOCKED', expected: true, actual: null }],
        }] } }],
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="sports" selectedClients={[]} />)
    fireEvent.click(await screen.findByText('申请改口径'))
    expect(screen.getByText(/原失败结论保留/)).toBeTruthy()
    expect(screen.queryByLabelText('确认人')).toBeNull()
    expect(screen.getByText(/缺少证据/)).toBeTruthy()
    expect(screen.getByText('新建复测草稿')).toBeTruthy()
    expect((screen.getByText('批准冻结并自动多端执行') as HTMLButtonElement).disabled).toBe(true)
  })

  it('批准前明确客服单会话写入范围与阻塞来源', async () => {
    const detail = {
      id: 10, title: '客服验收', status: 'in_review', quality_score: 85, release_verdict: 'PENDING',
      source_refs: { care: { smoke: true, scope: { extended: true, mobile: true, exchange: true, member_write: true }, rules: [{ id: 'K01', topic: '人工入口', rule: '默认机器人' }] },
        source_clauses: ['验收客服系统并转人工'] },
      quality_breakdown: { blocked_dependencies: 23 },
      items: [], ambiguities: [], exclusions: [], knowledge_patches: [],
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="demo-webapp" selectedClients={[]} />)
    expect(await screen.findByText(/专用测试坐席/)).toBeTruthy()
    expect(screen.getByText(/实机会在独立测试页发送消息/)).toBeTruthy()
    expect(screen.getByText(/两个 Test5 测试会员/)).toBeTruthy()
    expect(screen.getByText(/前置条件受阻 23 项/)).toBeTruthy()
    expect(screen.getByText(/K01 · 人工入口/)).toBeTruthy()
    expect(screen.getByText(/验收客服系统并转人工/)).toBeTruthy()
  })

  it('分开显示业务核验矩阵、浏览器会话和证据覆盖', async () => {
    const detail = {
      id: 1, title: '四端核验', status: 'completed', quality_score: 89, release_verdict: 'NO_GO',
      source_refs: { required_stages: ['initial'] }, quality_breakdown: { automatic_coverage: 100, manual_count: 0 },
      release_breakdown: { coverage: { target_percent: 75, evidence_percent: 50, required: 4, verified: 2, unresolved: 1 } },
      items: [{ id: 1, title: '首屏规则', execution_mode: 'news_evidence',
        target_clients: ['api', 'desktop_chromium', 'android_real_chrome', 'ios_real_safari'],
        execution_summary: { records: [
          { client: 'desktop_chromium', business_outcome: 'PASS', session_outcome: 'FAIL', outcome: 'FAIL' },
        ] } }],
      ambiguities: [], exclusions: [], knowledge_patches: [],
    }
    api.get.mockResolvedValueOnce([detail]).mockResolvedValueOnce(detail)
    render(<EvalWorkbenchPanel packSlug="demo-webapp" selectedClients={[]} />)
    expect(await screen.findByText('业务核验矩阵')).toBeTruthy()
    expect(screen.getByText('Web 会话 FAIL')).toBeTruthy()
    expect(screen.getByText(/有效证据 2\/4/)).toBeTruthy()
    expect(screen.getAllByText('未取证')).toHaveLength(3)
  })

  it('真机验收固定双端，单独展示初次串栏和切回结果', async () => {
    const view = { ids: ['basketball111'], expected_ids: ['football'], mixed: ['basketball111'], placeholders: [], aggregate_match: true }
    api.get.mockResolvedValue([])
    api.post.mockResolvedValueOnce({
      id: 9, title: '双端', scope_profile: 'mobile_h5', status: 'completed', release_verdict: 'NO_GO', quality_score: 89,
      ambiguities: [], exclusions: [], knowledge_patches: [],
      items: [{ id: 1, eval_set_id: 9, title: '资讯', target_clients: [], execution_mode: 'mobile_probe',
        execution_summary: { records: [{ client: 'ios_real_safari', outcome: 'FAIL', device: { screenshots: { initial: 'abc' }, news: [
          { ...view, phase: 'initial', status: 'FAIL' }, { ...view, mixed: [], phase: 'returned', status: 'PASS' },
        ] } }] } }],
    })
    render(<EvalWorkbenchPanel packSlug="demo-webapp" selectedClients={['desktop_chromium']} />)
    fireEvent.click(screen.getByText('生成双端 H5 验收集'))
    expect(await screen.findByText(/首次进入足球 · FAIL/)).toBeTruthy()
    expect(screen.getByText(/切回足球 · PASS/)).toBeTruthy()
    expect(screen.getByText('下载首屏截图')).toBeTruthy()
    expect(screen.getByText(/跨球类稿件 · basketball111/)).toBeTruthy()
    expect(api.post).toHaveBeenCalledWith('/eval-sets/generate', expect.objectContaining({
      scope_profile: 'mobile_h5', target_clients: ['android_real_chrome', 'ios_real_safari'], use_ai: false,
    }))
  })

  it.each([['应用变更', 'apply'], ['拒绝草案', 'reject']])('审核后刷新待处理列表：%s', async (label, decision) => {
    api.get.mockResolvedValueOnce([{ id: 9, proposed_title: '赛事规则', status: 'pending' }]).mockResolvedValue([])
    api.post.mockResolvedValue({})
    render(<KnowledgePatchTab canManage />)
    fireEvent.click(await screen.findByText('赛事规则'))
    fireEvent.click(screen.getByText(label))
    expect(await screen.findByText('当前没有符合条件的变更')).toBeTruthy()
    expect(api.post).toHaveBeenCalledWith('/knowledge/patches/9/apply', { decision })
  })

  it('可以翻页查看旧草案，并在切换审核状态后从第一页开始', async () => {
    const rows = Array.from({ length: 51 }, (_, i) => ({ id: 60 - i, proposed_title: '草案' + i }))
    api.get.mockResolvedValueOnce(rows).mockResolvedValueOnce(rows.slice(50)).mockResolvedValue([])
    render(<KnowledgePatchTab canManage />)
    fireEvent.click(await screen.findByText('下一页'))
    expect(await screen.findByText('草案50')).toBeTruthy()
    expect(api.get.mock.calls[1][1].params.before_id).toBe(11)
    fireEvent.click(screen.getByText('已拒绝'))
    expect(await screen.findByText('当前没有符合条件的变更')).toBeTruthy()
    expect(api.get.mock.calls[2][1].params).toMatchObject({ status: 'rejected', before_id: undefined })
  })

  it('只读用户无法提交变更或上传', async () => {
    api.get.mockResolvedValueOnce([{ id: 9, proposed_title: '赛事规则', status: 'pending' }])
      .mockResolvedValue({ items: [] })
    render(<><KnowledgePatchTab canManage={false} /><BusinessKbPanel canMaintain={false} /></>)
    expect(await screen.findByText('赛事规则')).toBeTruthy()
    expect(screen.queryByText('应用变更')).toBeNull()
    expect(screen.queryByLabelText('选择 XMind 文件')).toBeNull()
  })

  it('用表单上传文件，成功后刷新业务卡片', async () => {
    api.get.mockResolvedValue({ items: [] })
    api.post.mockResolvedValue({ path_count: 2, total_chunks: 1 })
    render(<BusinessKbPanel canMaintain />)
    const file = new File(['cases'], '足球.xmind')
    fireEvent.change(screen.getByLabelText('选择 XMind 文件'), { target: { files: [file] } })
    fireEvent.click(screen.getByText('上传并导入'))
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2))
    expect(api.post.mock.calls[0][0]).toBe('/knowledge/import-xmind')
    expect(api.post.mock.calls[0][1].get('file')).toBe(file)
  })
})
