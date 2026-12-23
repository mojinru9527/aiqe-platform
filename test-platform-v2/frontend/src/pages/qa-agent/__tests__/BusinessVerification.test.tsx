import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { QaPackSummary, QaRunRecord } from '@/api/qaAgent'
import { BusinessVerification } from '../BusinessVerification'
import { BusinessChecks } from '../BusinessChecks'

const pack = {
  slug: 'demo-webapp',
  native_news_nodes: { android: 'app' },
  suites: ['cross-end-sync', 'chat-recall-reconnect', 'halftime-ad-recovery'].map(suite_id => ({
    suite_id, environment: 'test', risk_level: 'L0',
  })),
  news_sites: [
    { site: 'g3_tv', label: 'camel(tv)', node: 'camel', sports: ['football', 'basketball'], locale: 'en' },
    { site: 'bball1', label: 'bball.example.com', node: 'bball1', sports: ['basketball'], locale: 'en' },
  ],
} as QaPackSummary

function renderForm() {
  const onRun = vi.fn()
  function Form() {
    const [active, setActive] = useState('cross-end-sync')
    return <BusinessVerification pack={pack} active={active} onSelect={setActive} busy={false} onRun={onRun} />
  }
  render(<Form />)
  return onRun
}

describe('多端业务核验', () => {
  it('只提交站点与球类目标，后台判定上线网站', () => {
    const submit = renderForm()
    expect(screen.getByText(/iPhone 待接入 Windows 真机自动化/)).toBeTruthy()
    expect(screen.getByText(/Android 原生应用单独核验 app 节点/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText(/资讯 ID/), { target: { value: '  abc-123  ' } })
    fireEvent.change(screen.getByLabelText('前端球类栏目'), { target: { value: 'basketball' } })
    fireEvent.click(screen.getByLabelText(/bball.example.com · node bball1/))
    fireEvent.click(screen.getByLabelText('Android'))
    fireEvent.click(screen.getByRole('button', { name: '开始核验' }))
    expect(submit).toHaveBeenCalledWith(pack.suites[0], {
      news_id: 'abc-123', sites: ['g3_tv', 'bball1'], sports: ['basketball'], clients: ['pc', 'h5', 'android'],
    })
  })

  it('未指定资讯时保留自动抽样，不能在无目标站点时执行', () => {
    const submit = renderForm()
    const button = screen.getByRole('button', { name: '开始核验' })
    fireEvent.click(button)
    expect(submit).toHaveBeenCalledWith(pack.suites[0], { sites: ['g3_tv'], clients: ['pc', 'h5'] })
    fireEvent.click(screen.getByLabelText(/主站 · node camel/))
    expect((button as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByLabelText(/bball.example.com/))
    fireEvent.change(screen.getByLabelText('前端球类栏目'), { target: { value: 'football' } })
    expect(screen.getByText(/没有所选栏目/)).toBeTruthy()
  })

  it('事件核验需要独立端，切换场景清空上一个场景目标', () => {
    const submit = renderForm()
    fireEvent.click(screen.getByRole('button', { name: '聊天室撤回与重连' }))
    fireEvent.click(screen.getByLabelText('H5'))
    expect((screen.getByRole('button', { name: '开始核验' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByLabelText('iOS'))
    expect(screen.getByText(/同一账号体系内选择两端/)).toBeTruthy()
    expect((screen.getByRole('button', { name: '开始核验' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByLabelText('H5'))
    fireEvent.click(screen.getByLabelText('Android'))
    expect(screen.getByLabelText('Web 原房间 ID')).toBeTruthy()
    expect(screen.getByLabelText('App 原房间 ID')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('数据库'))
    for (const input of screen.getAllByRole('textbox')) {
      fireEvent.change(input, { target: { value: input.getAttribute('placeholder') + '-id' } })
    }
    fireEvent.click(screen.getByRole('button', { name: '开始核验' }))
    expect(submit).toHaveBeenCalledWith(pack.suites[1], {
      event_id: 'event_id-id', room_id: 'room_id-id', message_id: 'message_id-id',
      control_room_id: 'control_room_id-id', control_message_id: 'control_message_id-id',
      app_event_id: 'app_event_id-id', app_room_id: 'app_room_id-id', app_message_id: 'app_message_id-id',
      app_control_room_id: 'app_control_room_id-id', app_control_message_id: 'app_control_message_id-id',
      clients: ['pc', 'ios', 'h5', 'android'], sources: ['db'],
      user_alias: 'user_alias-id', app_user_alias: 'app_user_alias-id',
    })
    fireEvent.click(screen.getByRole('button', { name: '中场广告关闭与恢复' }))
    expect(screen.queryByLabelText('Web 原房间 ID')).toBeNull()
    expect(screen.queryByLabelText('App 原房间 ID')).toBeNull()
    expect((screen.getByLabelText('关闭事件 ID') as HTMLInputElement).value).toEqual('')
    expect((screen.getByLabelText(/Konfi（必需）/) as HTMLInputElement).disabled).toBe(true)
    fireEvent.click(screen.getByLabelText('日志'))
    expect(screen.getByLabelText('跟踪 ID')).toBeTruthy()
    expect(screen.getByLabelText('服务名')).toBeTruthy()
  })

  it('独立显示 Web 和 App 侧的房管及对照证据', () => {
    const run = {
      total_cases: 1, passed_cases: 0, summary: { goal_suites: ['chat-recall-reconnect'] },
      cases: [{
        title: '撤回', case_id: 'CHAT', outcome: 'BLOCKED',
        assertions: ['web', 'app'].map((account_scope, i) => ({
          path: '管理端', kind: 'business_observation', expected: '全局撤回', status: i ? 'BLOCKED' : 'PASS',
          actual: i ? '缺少原生证据' : '已确认事件', scope: { account_scope },
        })),
      }],
    } as unknown as QaRunRecord
    render(<BusinessChecks run={run} />)
    expect(screen.getByText('Web 聊天室')).toBeTruthy()
    expect(screen.getByText('原生 App 聊天室')).toBeTruthy()
  })

  it('保留首屏误展示、切回后隐藏、缺端、回放身份和账号处置', () => {
    const run = {
      total_cases: 2, passed_cases: 0, summary: {
        goal_suites: ['cross-end-sync', 'chat-recall-reconnect'], evidence_mode: 'replay',
        account_leases_released: [{ status: 'QUARANTINED' }], auth_cleanup: [{ profile: 'admin_test', logout_verified: false }],
        issue_history: [{ label: '主站 PC', state_label: '持续', occurrences: 14 }],
      },
      cases: [{
        title: '资讯投放', outcome: 'FAIL', case_id: 'NEWS', detail: {
          target: { news_id: 'n-1', nodes: ['bball1', 'camel'], sport: 'basketball', clients: ['pc', 'h5'] },
        },
        assertions: ['initial', 'returned'].map((phase, i) => ({
          path: 'PC', ref: phase, kind: 'business_observation', expected: '应隐藏',
          status: i ? 'PASS' : 'FAIL', actual: i ? '未展示' : '误展示',
          scope: { site: 'g3_tv', node: 'camel', sport: 'football', sport_match: false, node_selected: true, phase },
        })),
      }, { title: '撤回', case_id: 'CHAT', outcome: 'BLOCKED', reasons: ['缺少 iOS 证据'] }],
    } as unknown as QaRunRecord
    render(<BusinessChecks run={run} />)
    for (const value of ['PC 首屏', 'PC 切回后', '球类不符', '上线网站已勾选', '误展示', '缺少 iOS 证据']) {
      expect(screen.getByText(value)).toBeTruthy()
    }
    expect(screen.getByText(/模拟回放/)).toBeTruthy()
    expect(screen.getByText(/账号未正常释放/)).toBeTruthy()
    expect(screen.getByText(/持续 · 累计 14 次/)).toBeTruthy()
  })
})
