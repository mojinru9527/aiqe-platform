import { type ReactNode } from 'react'
import { type ObsidianListPageProps } from '../patterns/ObsidianListPage'

interface UseObsidianPageOptions extends Omit<ObsidianListPageProps, 'children'> {
  fallback?: ReactNode
}

export function useObsidianPage(options: UseObsidianPageOptions) {
  const { fallback, ...pageProps } = options
  return {
    isObsidian: false,
    Page: ({ children }: { children: ReactNode }) => (
      <>
        {fallback}
        {children}
      </>
    ),
    pageProps,
  }
}
