import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import {
  type ColorTheme,
  DEFAULT_COLOR_THEME,
  getThemeCssPreset,
  getThemeDefinition,
  normalizeColorTheme,
} from '@/lib/themes'

export type ThemeMode = 'light' | 'dark' | 'system'

interface ThemeContextValue {
  mode: ThemeMode
  colorTheme: ColorTheme
  setMode: (mode: ThemeMode) => void
  setColorTheme: (theme: ColorTheme) => void
}

const ThemeContext = createContext<ThemeContextValue | undefined>(undefined)

const STORAGE_MODE_KEY = 'aiqe-theme-mode'
const STORAGE_COLOR_KEY = 'aiqe-theme-color'

function getStoredMode(): ThemeMode {
  try {
    const v = localStorage.getItem(STORAGE_MODE_KEY)
    if (v === 'light' || v === 'dark' || v === 'system') return v
  } catch {
    /* localStorage unavailable */
  }
  return 'light'
}

function getStoredColor(): ColorTheme {
  try {
    const v = localStorage.getItem(STORAGE_COLOR_KEY)
    return normalizeColorTheme(v)
  } catch {
    /* localStorage unavailable */
  }
  return DEFAULT_COLOR_THEME
}

function resolveSupportedMode(mode: ThemeMode, colorTheme: ColorTheme): ThemeMode {
  const theme = getThemeDefinition(colorTheme)
  if (theme.supportedModes.length === 1) return theme.preferredMode
  if (mode === 'system') return mode
  return (theme.supportedModes as readonly string[]).includes(mode) ? mode : theme.preferredMode
}

function applyTheme(mode: ThemeMode, colorTheme: ColorTheme) {
  const root = document.documentElement
  root.classList.remove('light', 'dark')

  const supportedMode = resolveSupportedMode(mode, colorTheme)
  const resolved =
    supportedMode === 'system'
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
        ? 'dark'
        : 'light'
      : supportedMode

  root.classList.add(resolved)
  root.dataset.theme = getThemeCssPreset(colorTheme)
  root.dataset.themeId = colorTheme
  delete root.dataset.uiTheme

  if (window.matchMedia('(prefers-reduced-transparency: reduce)').matches) {
    root.dataset.reducedTransparency = 'true'
  } else {
    delete root.dataset.reducedTransparency
  }
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [colorTheme, setColorThemeState] = useState<ColorTheme>(getStoredColor)
  const [mode, setModeState] = useState<ThemeMode>(() =>
    resolveSupportedMode(getStoredMode(), getStoredColor()),
  )

  const setMode = useCallback(
    (m: ThemeMode) => {
      const nextTheme: ColorTheme = m === 'dark' ? 'midnight-glass' : m === 'light' ? 'daylight-glass' : colorTheme
      const nextMode = resolveSupportedMode(m, nextTheme)
      setColorThemeState(nextTheme)
      setModeState(nextMode)
      try {
        localStorage.setItem(STORAGE_MODE_KEY, nextMode)
        localStorage.setItem(STORAGE_COLOR_KEY, nextTheme)
      } catch {
        /* noop */
      }
    },
    [colorTheme],
  )

  const setColorTheme = useCallback((c: ColorTheme) => {
    const normalized = normalizeColorTheme(c)
    setColorThemeState(normalized)
    const nextMode = resolveSupportedMode(getThemeDefinition(normalized).preferredMode, normalized)
    setModeState(nextMode)
    try {
      localStorage.setItem(STORAGE_MODE_KEY, nextMode)
      localStorage.setItem(STORAGE_COLOR_KEY, normalized)
    } catch {
      /* noop */
    }
  }, [])

  useEffect(() => {
    applyTheme(mode, colorTheme)
    try {
      localStorage.setItem(STORAGE_MODE_KEY, mode)
      localStorage.setItem(STORAGE_COLOR_KEY, colorTheme)
    } catch {
      /* noop */
    }
  }, [mode, colorTheme])

  return (
    <ThemeContext.Provider value={{ mode, colorTheme, setMode, setColorTheme }}>
      {children}
    </ThemeContext.Provider>
  )
}

export function useTheme() {
  const ctx = useContext(ThemeContext)
  if (!ctx) throw new Error('useTheme must be used within ThemeProvider')
  return ctx
}
