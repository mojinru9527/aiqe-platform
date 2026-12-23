import {
  COLOR_THEMES,
  DEFAULT_COLOR_THEME,
  type ColorTheme,
  type ThemeCssPreset,
} from '@/lib/themes'

export interface ThemeDefinition {
  id: ColorTheme
  version: `${number}.${number}.${number}`
  label: string
  labelZh: string
  status: 'experimental' | 'beta' | 'stable' | 'deprecated'
  supportedModes: ReadonlyArray<'light' | 'dark'>
  defaultMode: 'light' | 'dark'
  density: 'compact' | 'standard' | 'comfortable'
  topology: 'dashboard' | 'split-pane' | 'editorial' | 'spatial' | 'tactile'
  material: 'solid' | 'glass' | 'clay' | 'industrial'
  motionSignature: string
  interactionSignature: readonly string[]
  capabilities: ReadonlyArray<
    'spotlight' | 'spatial-chain' | 'fluid-transition' | 'tactile-press' | 'command-first'
  >
  fallbackThemeId: ColorTheme
  cssClass: ThemeCssPreset
}

const THEME_METADATA: Record<
  ColorTheme,
  Omit<ThemeDefinition, 'id' | 'label' | 'supportedModes' | 'defaultMode' | 'cssClass'>
> = {
  'daylight-glass': {
    version: '3.2.0',
    labelZh: '白昼玻璃',
    status: 'stable',
    density: 'standard',
    topology: 'spatial',
    material: 'glass',
    motionSignature: 'fluid-refraction',
    interactionSignature: ['glass-depth', 'fluid-transition', 'direct-manipulation'],
    capabilities: ['fluid-transition', 'spotlight'],
    fallbackThemeId: 'midnight-glass',
  },
  'midnight-glass': {
    version: '3.2.0',
    labelZh: '暗夜玻璃',
    status: 'stable',
    density: 'standard',
    topology: 'spatial',
    material: 'glass',
    motionSignature: 'fluid-refraction',
    interactionSignature: ['glass-depth', 'fluid-transition', 'direct-manipulation'],
    capabilities: ['fluid-transition', 'spotlight'],
    fallbackThemeId: 'daylight-glass',
  },
}

export const UI_THEMES: readonly ThemeDefinition[] = COLOR_THEMES.map((theme) => ({
  id: theme.id,
  label: theme.name,
  supportedModes: theme.supportedModes,
  defaultMode: theme.preferredMode,
  cssClass: theme.cssPreset,
  ...THEME_METADATA[theme.id],
}))

const UI_THEME_BY_ID = new Map(UI_THEMES.map((theme) => [theme.id, theme]))

export function getUiTheme(id: ColorTheme): ThemeDefinition | undefined {
  return UI_THEME_BY_ID.get(id)
}

export function getDefaultUiTheme(): ThemeDefinition {
  return UI_THEME_BY_ID.get(DEFAULT_COLOR_THEME)!
}
