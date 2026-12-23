import { describe, expect, it } from 'vitest'
import { getDefaultUiTheme, getUiTheme, UI_THEMES } from '../registry'

describe('UI theme registry (strictly 2 Liquid Glass themes)', () => {
  it('registers only daylight-glass and midnight-glass', () => {
    expect(UI_THEMES).toHaveLength(2)
    expect(UI_THEMES.map((t) => t.id)).toEqual(['daylight-glass', 'midnight-glass'])
    expect(getDefaultUiTheme().id).toBe('daylight-glass')
    expect(getUiTheme('midnight-glass')?.defaultMode).toBe('dark')
  })
})
