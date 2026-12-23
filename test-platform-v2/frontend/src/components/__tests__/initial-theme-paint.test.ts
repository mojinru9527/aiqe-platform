import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'

const indexHtml = readFileSync(resolve(process.cwd(), 'index.html'), 'utf8')
const themeBootstrap = readFileSync(resolve(process.cwd(), 'public/theme-bootstrap.js'), 'utf8')
const appMain = readFileSync(resolve(process.cwd(), 'src/main.tsx'), 'utf8')

function runThemeBootstrap({ mode, colorTheme, prefersDark = false }: { mode?: string; colorTheme?: string; prefersDark?: boolean }) {
  localStorage.clear()
  document.documentElement.className = ''
  delete document.documentElement.dataset.theme
  delete document.documentElement.dataset.themeId
  delete document.documentElement.dataset.uiTheme

  if (mode) localStorage.setItem('aiqe-theme-mode', mode)
  if (colorTheme) localStorage.setItem('aiqe-theme-color', colorTheme)
  vi.stubGlobal('matchMedia', vi.fn((query: string) => ({ matches: query === '(prefers-color-scheme: dark)' ? prefersDark : false })))
  expect(indexHtml).toContain('<script src="/theme-bootstrap.js"></script>')
  window.Function(themeBootstrap)()
}

describe('initial theme paint (2-theme Liquid Glass)', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
  })

  it('applies daylight-glass by default before React mounts', () => {
    runThemeBootstrap({})
    expect(document.documentElement.classList.contains('light')).toBe(true)
    expect(document.documentElement.dataset.theme).toBe('daylight-glass')
  })

  it('migrates legacy obsidian-flow to midnight-glass', () => {
    runThemeBootstrap({ colorTheme: 'obsidian-flow' })
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    expect(document.documentElement.dataset.theme).toBe('midnight-glass')
    expect(document.documentElement.hasAttribute('data-ui-theme')).toBe(false)
  })

  it('keeps legacy theme-lab CSS out of production entry', () => {
    expect(appMain).not.toContain('theme-lab')
  })
})
