import { describe, expect, it } from 'vitest'
import {
  COLOR_THEMES,
  DEFAULT_COLOR_THEME,
  getThemeCssPreset,
  getThemeDefinition,
  normalizeColorTheme,
} from '@/lib/themes'

describe('Liquid Glass 2-theme registry', () => {
  it('exposes strictly 2 Apple Liquid Glass themes (Daylight & Midnight)', () => {
    expect(COLOR_THEMES.map((t) => t.id)).toEqual(['daylight-glass', 'midnight-glass'])
    expect(DEFAULT_COLOR_THEME).toBe('daylight-glass')
  })

  it('normalizes legacy 5-theme values into daylight-glass or midnight-glass', () => {
    expect(normalizeColorTheme('apple')).toBe('daylight-glass')
    expect(normalizeColorTheme('clay')).toBe('daylight-glass')
    expect(normalizeColorTheme('obsidian-flow')).toBe('midnight-glass')
    expect(normalizeColorTheme('cyberpunk')).toBe('midnight-glass')
    expect(normalizeColorTheme('unknown')).toBe('daylight-glass')
  })

  it('returns matching CSS presets and supported modes', () => {
    expect(getThemeCssPreset('daylight-glass')).toBe('daylight-glass')
    expect(getThemeCssPreset('midnight-glass')).toBe('midnight-glass')
    expect(getThemeDefinition('daylight-glass').preferredMode).toBe('light')
    expect(getThemeDefinition('midnight-glass').preferredMode).toBe('dark')
  })
})
