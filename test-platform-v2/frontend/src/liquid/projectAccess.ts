import { createContext, useContext } from 'react'
import { useQuery } from '@tanstack/react-query'
import client from '@/api/client'
import { useAuthStore } from '@/stores/auth'

export interface ProjectActions {
  execute: boolean
  review: boolean
  onboard: boolean
  private_targets: boolean
}

interface ScopedActions extends ProjectActions {
  project_id: number
  user_id: number
}

const denied: ProjectActions = { execute: false, review: false, onboard: false, private_targets: false }

export const ProjectAccess = createContext<ProjectActions>(denied)
export const useProjectActions = () => useContext(ProjectAccess)

/** Project membership and ownership can grant more than the global sign-in role. */
export function useCurrentProjectActions() {
  const project = useAuthStore(s => s.currentProjectId)
  const user = useAuthStore(s => s.user?.id)
  const query = useQuery({
    queryKey: ['liquid-business-access', user, project],
    enabled: Boolean(user && project),
    retry: false,
    queryFn: async ({ signal }) => {
      const data = await client.get<unknown, ScopedActions>('/qa-agent/business/access', { signal })
      if (data.project_id !== project || data.user_id !== user) throw new Error('项目或用户已变化，请重新读取权限。')
      return data
    },
  })
  const valid = !query.isError && query.data?.project_id === project && query.data?.user_id === user
  return {
    actions: (valid && query.data) || denied,
    loading: query.isLoading,
    error: query.error,
    refresh: query.refetch,
  }
}
