(() => {
  const defaultTheme = 'daylight-glass'
  const knownThemes = new Set(['daylight-glass', 'midnight-glass'])
  const legacyDarkThemes = new Set(['obsidian-flow', 'cyberpunk', 'xlab', 'liquid-glass', 'dark-minimal'])
  let mode = 'light'
  let colorTheme = defaultTheme

  try {
    const storedMode = localStorage.getItem('aiqe-theme-mode')
    const storedTheme = localStorage.getItem('aiqe-theme-color')
    if (storedMode === 'light' || storedMode === 'dark' || storedMode === 'system') {
      mode = storedMode
    }
    if (storedTheme) {
      if (knownThemes.has(storedTheme)) colorTheme = storedTheme
      else if (legacyDarkThemes.has(storedTheme)) colorTheme = 'midnight-glass'
    }
  } catch {
    // Storage can be unavailable in private or hardened browsing modes.
  }

  const prefersDark = window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false
  const resolvedMode =
    colorTheme === 'midnight-glass'
      ? 'dark'
      : mode === 'system'
        ? prefersDark ? 'dark' : 'light'
        : mode
  const root = document.documentElement

  root.classList.remove('light', 'dark')
  root.classList.add(resolvedMode)
  root.dataset.theme = colorTheme
  root.dataset.themeId = colorTheme
  delete root.dataset.uiTheme
})()
