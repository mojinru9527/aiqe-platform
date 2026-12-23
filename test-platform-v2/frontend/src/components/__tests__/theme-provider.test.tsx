import { render, fireEvent } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ThemeProvider, useTheme } from '../theme-provider'

function ThemeHarness() {
  const { mode, colorTheme, setMode, setColorTheme } = useTheme()
  return (
    <div>
      <span data-testid="mode">{mode}</span>
      <span data-testid="theme">{colorTheme}</span>
      <button onClick={() => setColorTheme('midnight-glass')}>midnight</button>
      <button onClick={() => setColorTheme('daylight-glass')}>daylight</button>
      <button onClick={() => setMode('dark')}>dark</button>
      <button onClick={() => setMode('light')}>light</button>
    </div>
  )
}

describe('ThemeProvider (2-theme Liquid Glass)', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
  })

  it('defaults to daylight-glass and toggles cleanly to midnight-glass', () => {
    const { getByTestId, getByText } = render(
      <ThemeProvider>
        <ThemeHarness />
      </ThemeProvider>,
    )
    expect(getByTestId('theme').textContent).toBe('daylight-glass')
    expect(getByTestId('mode').textContent).toBe('light')
    expect(document.documentElement.classList.contains('light')).toBe(true)

    fireEvent.click(getByText('midnight'))
    expect(getByTestId('theme').textContent).toBe('midnight-glass')
    expect(getByTestId('mode').textContent).toBe('dark')
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    expect(localStorage.getItem('aiqe-theme-color')).toBe('midnight-glass')
  })
})
