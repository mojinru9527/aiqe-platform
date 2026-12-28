import { create } from 'zustand'

export type LiquidTheme = 'daylight' | 'midnight'
export type SettingsTab = 'envs' | 'devices' | 'llm' | 'accounts' | 'safety'
export type ProdWriteMode = 'STRICT_READONLY' | 'CONTROLLED_CANARY'

const STORAGE_THEME_KEY = 'aiqe-liquid-theme'
const STORAGE_PACK_KEY = 'aiqe-liquid-pack-slug'
const STORAGE_PROD_MODE_KEY = 'aiqe-prod-write-modes'
const STORAGE_ACTIVE_RUN_KEY = 'aiqe-active-run-id'

function selectionKey(key: string, scope: string) {
  return key + '/' + scope
}

export function versionKey(scope: string, pack: string) {
  return 'aiqe-version/' + scope + '/' + pack
}

export function selectVersion<T extends { id: string }>(items: T[], active: string, key: string) {
  let previous = ''
  try { previous = sessionStorage.getItem(key) ?? '' } catch { /* storage unavailable */ }
  return items.find(v => v.id === active) ?? items.find(v => v.id === previous) ?? items[0]
}

function readStoredSelection(scope: string) {
  let activePackSlug = ''
  let activeRunId = ''
  if (scope) {
    try {
      activePackSlug = localStorage.getItem(selectionKey(STORAGE_PACK_KEY, scope)) || ''
      if (activePackSlug) {
        activeRunId = sessionStorage.getItem(selectionKey(STORAGE_ACTIVE_RUN_KEY, scope) + '/' + activePackSlug) || ''
      }
    } catch {
      // Storage may be disabled. Never restore an unscoped workspace from an older build.
    }
  }
  return { activeScope: scope, activePackSlug, activeRunId }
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

function readStoredProdModes(scope: string): Record<string, ProdWriteMode> {
  try {
    const raw = localStorage.getItem(selectionKey(STORAGE_PROD_MODE_KEY, scope))
    if (raw) return JSON.parse(raw) as Record<string, ProdWriteMode>
  } catch {
    /* ignore */
  }
  return {}
}

interface LiquidState {
  theme: LiquidTheme
  activeScope: string
  bindScope: (scope: string) => void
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
  setActivePackSlug: (slug: string, remember?: boolean) => void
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
  ...readStoredSelection(''),
  bindScope: (scope) => {
    if (get().activeScope === scope) return
    set({
      ...readStoredSelection(scope),
      activeEnvName: 'test',
      activeVersionId: '',
      onboardingOpen: false,
      onboardingMode: 'new',
      settingsOpen: false,
      prodWriteModes: readStoredProdModes(scope),
    })
  },
  activeEnvName: 'test',
  activeVersionId: '',
  sidebarCollapsed: false,
  settingsOpen: false,
  settingsTab: 'envs',
  onboardingOpen: false,
  onboardingMode: 'new',
  prodWriteModes: {},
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
  setActivePackSlug: (slug, remember = true) => {
    const { activeScope } = get()
    try {
      if (activeScope) {
        const key = selectionKey(STORAGE_PACK_KEY, activeScope)
        if (remember && slug) localStorage.setItem(key, slug)
        else localStorage.removeItem(key)
      }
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
      const { activeScope, activePackSlug } = get()
      if (activeScope && activePackSlug) {
        const key = selectionKey(STORAGE_ACTIVE_RUN_KEY, activeScope) + '/' + activePackSlug
        if (runId) sessionStorage.setItem(key, runId)
        else sessionStorage.removeItem(key)
      }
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
        if (state.activeScope) localStorage.setItem(selectionKey(STORAGE_PROD_MODE_KEY, state.activeScope), JSON.stringify(next))
      } catch {
        /* noop */
      }
      return { prodWriteModes: next }
    }),
  resetSessionState: () => {
    get().setActiveRunId('')
    get().setActivePackSlug('')
    get().bindScope('')
  },
}))
