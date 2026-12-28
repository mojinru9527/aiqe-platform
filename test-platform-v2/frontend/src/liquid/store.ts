import { create } from 'zustand'

export type LiquidTheme = 'daylight' | 'midnight'
export type SettingsTab = 'envs' | 'devices' | 'llm' | 'accounts' | 'safety'
export type ProdWriteMode = 'STRICT_READONLY' | 'CONTROLLED_CANARY'

const STORAGE_THEME_KEY = 'aiqe-liquid-theme'
const STORAGE_PACK_KEY = 'aiqe-liquid-pack-slug'
const STORAGE_PROD_MODE_KEY = 'aiqe-prod-write-modes'
const STORAGE_ACTIVE_RUN_KEY = 'aiqe-active-run-id'

function readStoredActiveRunId(): string {
  try {
    return sessionStorage.getItem(STORAGE_ACTIVE_RUN_KEY) || ''
  } catch {
    return ''
  }
}

function readStoredPackSlug(): string {
  try {
    return localStorage.getItem(STORAGE_PACK_KEY) || 'demo-webapp'
  } catch {
    return 'demo-webapp'
  }
}

function readStoredTheme(): LiquidTheme {
  try {
    const raw = localStorage.getItem(STORAGE_THEME_KEY)
    if (raw === 'daylight' || raw === 'midnight') return raw
  } catch {
    /* ignore storage errors */
  }
  return 'daylight'
}

function readStoredProdModes(): Record<string, ProdWriteMode> {
  try {
    const raw = localStorage.getItem(STORAGE_PROD_MODE_KEY)
    if (raw) return JSON.parse(raw) as Record<string, ProdWriteMode>
  } catch {
    /* ignore */
  }
  return {}
}

interface LiquidState {
  theme: LiquidTheme
  activePackSlug: string
  activeEnvName: string
  activeVersionId: string
  activeRunId: string
  sidebarCollapsed: boolean
  settingsOpen: boolean
  settingsTab: SettingsTab
  onboardingOpen: boolean
  onboardingMode: 'new' | 'supplement'
  prodWriteModes: Record<string, ProdWriteMode>
  setTheme: (theme: LiquidTheme) => void
  toggleTheme: () => void
  setActivePackSlug: (slug: string) => void
  setActiveEnvName: (env: string) => void
  setActiveVersionId: (versionId: string) => void
  setActiveRunId: (runId: string) => void
  toggleSidebar: () => void
  openSettings: (tab?: SettingsTab) => void
  closeSettings: () => void
  setSettingsTab: (tab: SettingsTab) => void
  setOnboardingOpen: (open: boolean) => void
  openOnboarding: (mode?: 'new' | 'supplement') => void
  setProdWriteMode: (envKey: string, mode: ProdWriteMode) => void
  resetSessionState: () => void
}

export const useLiquidStore = create<LiquidState>((set, get) => ({
  theme: readStoredTheme(),
  activePackSlug: readStoredPackSlug(),
  activeEnvName: 'test',
  activeVersionId: '',
  activeRunId: readStoredActiveRunId(),
  sidebarCollapsed: false,
  settingsOpen: false,
  settingsTab: 'envs',
  onboardingOpen: false,
  onboardingMode: 'new',
  prodWriteModes: readStoredProdModes(),
  setTheme: (theme) => {
    try {
      localStorage.setItem(STORAGE_THEME_KEY, theme)
    } catch {
      /* noop */
    }
    set({ theme })
  },
  toggleTheme: () =>
    set((state) => {
      const next: LiquidTheme = state.theme === 'daylight' ? 'midnight' : 'daylight'
      try {
        localStorage.setItem(STORAGE_THEME_KEY, next)
      } catch {
        /* noop */
      }
      return { theme: next }
    }),
  setActivePackSlug: (slug) => {
    try {
      localStorage.setItem(STORAGE_PACK_KEY, slug)
    } catch {
      /* noop */
    }
    if (get().activePackSlug !== slug) {
      get().setActiveRunId('')
      set({ activePackSlug: slug, activeVersionId: '' })
    }
  },
  setActiveEnvName: (env) => {
    if (env !== get().activeEnvName) get().setActiveRunId('')
    set({ activeEnvName: env })
  },
  setActiveVersionId: (versionId) => {
    if (get().activeVersionId && get().activeVersionId !== versionId) get().setActiveRunId('')
    set({ activeVersionId: versionId })
  },
  setActiveRunId: (runId) => {
    try {
      if (runId) sessionStorage.setItem(STORAGE_ACTIVE_RUN_KEY, runId)
      else sessionStorage.removeItem(STORAGE_ACTIVE_RUN_KEY)
    } catch {
      /* noop */
    }
    set({ activeRunId: runId })
  },
  toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),
  openSettings: (tab = 'envs') => set({ settingsOpen: true, settingsTab: tab }),
  closeSettings: () => set({ settingsOpen: false }),
  setSettingsTab: (tab) => set({ settingsTab: tab }),
  setOnboardingOpen: (open) => set({ onboardingOpen: open }),
  openOnboarding: (mode = 'new') => set({ onboardingOpen: true, onboardingMode: mode }),
  setProdWriteMode: (envKey, mode) =>
    set((state) => {
      const next = { ...state.prodWriteModes, [envKey]: mode }
      try {
        localStorage.setItem(STORAGE_PROD_MODE_KEY, JSON.stringify(next))
      } catch {
        /* noop */
      }
      return { prodWriteModes: next }
    }),
  resetSessionState: () => {
    try {
      localStorage.removeItem(STORAGE_PACK_KEY)
      sessionStorage.removeItem(STORAGE_ACTIVE_RUN_KEY)
    } catch {
      /* noop */
    }
    set({ activePackSlug: '', activeVersionId: '', activeRunId: '', onboardingOpen: false, onboardingMode: 'new' })
  },
}))
