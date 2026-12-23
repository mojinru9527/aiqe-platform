import { useQuery } from '@tanstack/react-query'
import { Globe, Plus } from 'lucide-react'
import { listReleaseVersions } from '../api'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

export default function FoundationHome({ sectionTitle = '版本测试工作台' }: { sectionTitle?: string }) {
  const { activePackSlug, openSettings, setOnboardingOpen } = useLiquidStore()

  const { data: versionsData } = useQuery({
    queryKey: ['liquid-versions', activePackSlug],
    queryFn: () => listReleaseVersions(activePackSlug),
    retry: false,
  })

  const versions = versionsData?.items || []

  return (
    <div className="space-y-4">
      <GlassPanel className="flex flex-wrap items-center justify-between gap-4 p-6">
        <div className="space-y-1">
          <GlassBadge tone="accent">Apple Liquid Glass v3 · 实时后端联通</GlassBadge>
          <h1 className="text-xl font-bold tracking-tight">{sectionTitle}</h1>
          <p className="lg-muted text-xs">
            当前配置包：<span className="font-mono font-semibold">{activePackSlug}</span> · 已持久版本数：{versions.length}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <GlassButton variant="primary" onClick={() => setOnboardingOpen(true)}>
            <Plus className="size-3.5" aria-hidden="true" />
            <span>3 步导入新项目与一键体检</span>
          </GlassButton>
          <GlassButton onClick={() => openSettings('envs')}>
            <Globe className="size-3.5" aria-hidden="true" />
            <span>管理目标环境与生产双档策略</span>
          </GlassButton>
        </div>
      </GlassPanel>
    </div>
  )
}
