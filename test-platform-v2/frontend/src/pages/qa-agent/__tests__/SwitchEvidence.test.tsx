import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { SwitchEvidence } from '../LogoutEvidence'

describe('换号证据', () => {
  it('对照消息已经送达时仍区分未读数缺失与零', () => {
    const device = {
      counter_probe: { before: { single_control: true, readable: false }, after: { readable: true } },
    }
    const { container, rerender } = render(<SwitchEvidence device={device} />)
    expect(container.textContent).toContain('发送前未取证')
    expect(container.textContent).toContain('发送后可读')
    rerender(<SwitchEvidence device={{ before_after_unread: [0, null] }} />)
    expect(container.textContent).toContain('发送前 0')
    expect(container.textContent).toContain('发送后 未取证')
  })

  it('只展示三次均不可见的有效采样，不暴露图片地址或草稿', () => {
    const sample = (total: unknown) => ({
      inbox_switch: { profile_images: Array(3).fill([total, 0, 0]), source: 'private-image' },
      switch_counts: { nonempty: 1, value: 'private-draft' },
    })
    const { container, rerender } = render(<SwitchEvidence device={sample(1)} />)
    expect(container.textContent).toContain('三次采样均不可见')
    expect(container.textContent).toContain('已停止操作')
    expect(container.textContent).not.toContain('private')
    rerender(<SwitchEvidence device={sample('1')} />)
    expect(container.textContent).not.toContain('均不可见')
  })
})
