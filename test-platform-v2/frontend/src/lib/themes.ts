export const COLOR_THEMES = [
  {
    id: 'daylight-glass',
    number: '01',
    label: '白昼玻璃',
    name: 'Daylight Glass',
    description: 'Apple 液态玻璃 × 明亮日间协作',
    preview: ['#0071e3', '#eef4ff', '#0f172a'],
    cssPreset: 'daylight-glass',
    preferredMode: 'light',
    supportedModes: ['light'],
  },
  {
    id: 'midnight-glass',
    number: '02',
    label: '暗夜玻璃',
    name: 'Midnight Glass',
    description: 'Apple 液态玻璃 × 深邃夜间值守',
    preview: ['#3898ff', '#070a12', '#f1f5f9'],
    cssPreset: 'midnight-glass',
    preferredMode: 'dark',
    supportedModes: ['dark'],
  },
] as const

export type ColorTheme = (typeof COLOR_THEMES)[number]['id']
export type ThemeCssPreset = (typeof COLOR_THEMES)[number]['cssPreset']
export type ColorThemeDefinition = (typeof COLOR_THEMES)[number]

export const DEFAULT_COLOR_THEME: ColorTheme = 'daylight-glass'

const THEME_BY_ID = new Map<ColorTheme, ColorThemeDefinition>(
  COLOR_THEMES.map((theme) => [theme.id, theme]),
)

export const LEGACY_THEME_ALIASES = {
  apple: 'daylight-glass',
  clay: 'daylight-glass',
  blue: 'daylight-glass',
  crystal: 'daylight-glass',
  warm: 'daylight-glass',
  column: 'daylight-glass',
  nature: 'daylight-glass',
  cyberpunk: 'midnight-glass',
  xlab: 'midnight-glass',
  'dark-minimal': 'midnight-glass',
  'liquid-glass': 'midnight-glass',
  'obsidian-flow': 'midnight-glass',
  liquid: 'midnight-glass',
} as const satisfies Record<string, ColorTheme>

export function normalizeColorTheme(value: unknown): ColorTheme {
  if (typeof value !== 'string') return DEFAULT_COLOR_THEME
  if (THEME_BY_ID.has(value as ColorTheme)) return value as ColorTheme
  return LEGACY_THEME_ALIASES[value as keyof typeof LEGACY_THEME_ALIASES] ?? DEFAULT_COLOR_THEME
}

export function getThemeDefinition(theme: ColorTheme): ColorThemeDefinition {
  return THEME_BY_ID.get(theme) ?? THEME_BY_ID.get(DEFAULT_COLOR_THEME)!
}

export function getThemeCssPreset(theme: ColorTheme): ThemeCssPreset {
  return getThemeDefinition(theme).cssPreset
}
