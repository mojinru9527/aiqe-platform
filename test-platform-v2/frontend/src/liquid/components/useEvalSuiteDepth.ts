import { useEffect, useMemo, useState, type ChangeEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { importOnboardingDoc, listAdversarialPlaybooks } from '../api'

export function useEvalSuiteDepth(packSlug: string, reqText: string, onAppendReq: (text: string) => void) {
  const [debouncedReq, setDebouncedReq] = useState('')
  const [selectedPbs, setSelectedPbs] = useState<string[]>([])
  const [userTouchedPbs, setUserTouchedPbs] = useState(false)
  const [sourceDocSummary, setSourceDocSummary] = useState<Record<string, unknown> | undefined>(undefined)

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedReq(reqText.trim().slice(0, 1200)), 250)
    return () => window.clearTimeout(timer)
  }, [reqText])

  const { data: playbooksRes } = useQuery({
    queryKey: ['liquid-playbooks', packSlug, debouncedReq],
    queryFn: () => listAdversarialPlaybooks(debouncedReq),
    retry: false,
  })
  const playbooks = useMemo(() => playbooksRes?.items || [], [playbooksRes])

  useEffect(() => {
    if (userTouchedPbs || playbooks.length === 0) return
    const autoIds = playbooks
      .filter((p) => p.recommended || p.matched_score > 0 || p.playbook.default_enabled)
      .map((p) => p.playbook.playbook_id)
    setSelectedPbs(autoIds)
  }, [playbooks, userTouchedPbs])

  const togglePlaybook = (id: string) => {
    setUserTouchedPbs(true)
    setSelectedPbs((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const applyRecommended = () => {
    const ids = playbooks
      .filter((p) => p.recommended || p.matched_score > 0)
      .map((p) => p.playbook.playbook_id)
    setSelectedPbs(ids)
    setUserTouchedPbs(false)
    toast.success(`已按需求自动采纳 ${ids.length} 个推荐对抗模式库`)
  }

  const handleImportDocFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    try {
      const content = await file.text()
      const res = await importOnboardingDoc({ filename: file.name, content })
      const lines = res.requirement_points.map((p, idx) => `${idx + 1}. ${p.text}`).join('\n')
      if (lines) onAppendReq(lines)
      setSourceDocSummary({
        filename: res.filename,
        source_type: res.source_type,
        point_count: res.requirement_points.length,
        redline_count: res.redline_count,
      })
      toast.success(`已导入 ${res.filename}：解析 ${res.requirement_points.length} 条需求（红线 ${res.redline_count} 项）`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '导入需求文档失败')
    }
  }

  return { playbooks, selectedPbs, togglePlaybook, applyRecommended, sourceDocSummary, handleImportDocFile }
}
