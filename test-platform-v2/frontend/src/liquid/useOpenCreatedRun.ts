import { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router'
import { useLiquidStore } from './store'

/** An in-flight launch must not replace another project, version, or newly opened report. */
export function useOpenCreatedRun() {
  const navigate = useNavigate()
  const start = useLiquidStore()
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  return (id: string) => {
    const now = useLiquidStore.getState()
    if (!mounted.current || now.activeScope !== start.activeScope || now.activeRunId !== start.activeRunId
      || now.activePackSlug !== start.activePackSlug || now.activeVersionId !== start.activeVersionId
      || now.activeEnvName !== start.activeEnvName) return
    now.setActiveRunId(id)
    navigate('/v3/workspace')
  }
}
