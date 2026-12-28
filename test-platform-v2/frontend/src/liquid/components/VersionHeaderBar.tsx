import { useProjectActions } from '../projectAccess'
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, FlaskConical, Lock, Plus, Settings, ShieldAlert } from 'lucide-react'
import { toast } from 'sonner'
import { updateEnvironment } from '@/api/environment'
import type { Environment } from '@/types'
import { createReleaseVersion, type ReleaseVersionItem } from '../api'
import { GlassBadge, GlassButton, GlassModal, GlassPanel } from '../primitives'
import { useLiquidStore, type ProdWriteMode } from '../store'

interface Props {
  versions: ReleaseVersionItem[]
  activeVersion: ReleaseVersionItem | null
  environments: Environment[]
  onSelectVersion: (id: string) => void
  onVersionCreated: (v: ReleaseVersionItem) => void
  onOpenSignoff: () => void
}

const STATUS_META: Record<string, { label: string; tone: 'neutral' | 'success' | 'warning' | 'danger' }> = {
  TESTING: { label: '测试中', tone: 'neutral' },
  GO: { label: '验收通过 (GO)', tone: 'success' },
  CONDITIONAL_GO: { label: '有条件通过 (CONDITIONAL GO)', tone: 'warning' },
  NO_GO: { label: '不通过 (NO_GO)', tone: 'danger' },
}

export function VersionHeaderBar({
  versions,
  activeVersion,
  environments,
  onSelectVersion,
  onVersionCreated,
  onOpenSignoff,
}: Props) {
  const queryClient = useQueryClient()
  const { execute } = useProjectActions()
  const { activePackSlug, activeEnvName, setActiveEnvName, openSettings, prodWriteModes, setProdWriteMode } =
    useLiquidStore()
  const [newOpen, setNewOpen] = useState(false)
  const [code, setCode] = useState('')
  const [title, setTitle] = useState('')
  const [saving, setSaving] = useState(false)

  const currentEnv = environments.find((e) => e.name === activeEnvName || e.env_type === activeEnvName)
  const isProd = Boolean(currentEnv?.is_production || currentEnv?.env_type === 'prod' || activeEnvName === 'prod')
  const modeKey = `${activePackSlug}:${currentEnv?.id ?? 'prod'}`
  const prodMode: ProdWriteMode = prodWriteModes[modeKey] || currentEnv?.prod_write_mode || 'STRICT_READONLY'
  const statusInfo = STATUS_META[activeVersion?.status || 'TESTING'] || STATUS_META.TESTING

  const handleProdModeChange = async (mode: ProdWriteMode) => {
    setProdWriteMode(modeKey, mode)
    if (!currentEnv?.id) return
    try {
      await updateEnvironment(currentEnv.id, { prod_write_mode: mode })
      void queryClient.invalidateQueries({ queryKey: ['liquid-environments'] })
      toast.success(`生产写策略已持久化为 ${mode}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存生产写策略失败')
    }
  }

  const handleCreate = async () => {
    if (!code.trim()) {
      toast.error('请输入版本号（如 v2.6.0）')
      return
    }
    setSaving(true)
    try {
      const created = await createReleaseVersion({
        version_code: code.trim(),
        title: title.trim() || code.trim(),
        pack_slug: activePackSlug,
      })
      onVersionCreated(created)
      setCode('')
      setTitle('')
      setNewOpen(false)
      toast.success(`已新建版本 ${created.version_code}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '创建版本失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-3">
      <GlassPanel className="flex flex-wrap items-center justify-between gap-4 p-4 sm:p-5">
        <div className="min-w-0 space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="选择测试版本"
              value={activeVersion?.id || ''}
              onChange={(e) => onSelectVersion(e.target.value)}
              className="glass-pill cursor-pointer rounded-full px-3.5 py-1 text-sm font-bold focus:outline-none"
              style={{ color: 'var(--lg-text)' }}
            >
              {versions.length === 0 ? (
                <option value="">暂无版本（请新建）</option>
              ) : (
                versions.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.version_code} · {v.title}
                  </option>
                ))
              )}
            </select>
            <GlassBadge tone={statusInfo.tone}>{statusInfo.label}</GlassBadge>

            <div className="glass-pill inline-flex items-center gap-1 rounded-full py-0.5 pl-2.5 pr-1 text-xs">
              <span className="lg-muted">目标环境:</span>
              <select
                aria-label="切换目标环境"
                value={activeEnvName}
                onChange={(e) => setActiveEnvName(e.target.value)}
                className="cursor-pointer bg-transparent pr-1 font-semibold focus:outline-none"
                style={{ color: 'var(--lg-text)' }}
              >
                {environments.length === 0 ? (
                  <option value="">未配置目标环境（点右侧管理）</option>
                ) : (
                  Array.from(new Map(environments.map((e) => [e.env_type || e.name, e])).values()).map((e) => (
                    <option key={e.env_type || e.name} value={e.env_type || e.name}>
                      {e.env_type || e.name} · {e.name}
                    </option>
                  ))
                )}
              </select>
              <button
                type="button"
                onClick={() => openSettings('envs')}
                className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium hover:opacity-85"
                style={{ background: 'var(--lg-accent-soft)', color: 'var(--lg-accent)' }}
              >
                <Settings className="size-3" aria-hidden="true" />
                <span>管理</span>
              </button>
            </div>
          </div>
          <div className="lg-muted text-xs">
            {activeVersion?.signed_by
              ? `签发人：${activeVersion.signed_by}${
                  activeVersion.status === 'CONDITIONAL_GO' && activeVersion.waiver?.approver
                    ? ` · 豁免审批：${String(activeVersion.waiver.approver)}${
                        activeVersion.waiver.ticket ? ` (${String(activeVersion.waiver.ticket)})` : ''
                      }`
                    : ''
                } · 备注：${activeVersion.sign_note || '无'} · 已反哺知识 ${activeVersion.fed_back_count} 条`
              : `配置包 ${activePackSlug} · 已反哺知识 ${activeVersion?.fed_back_count ?? 0} 条`}
          </div>
        </div>

        {execute && <div className="flex flex-wrap items-center gap-2">
          <GlassButton size="sm" onClick={() => setNewOpen(true)}>
            <Plus className="size-3.5" aria-hidden="true" />
            <span>新建版本</span>
          </GlassButton>
          <GlassButton variant="success" size="sm" disabled={!activeVersion} onClick={onOpenSignoff}>
            <CheckCircle2 className="size-3.5" aria-hidden="true" />
            <span>签发本版本结论</span>
          </GlassButton>
        </div>}
      </GlassPanel>

      {isProd && (
        <GlassPanel
          className="flex flex-wrap items-center justify-between gap-2 rounded-2xl px-4 py-3 text-xs"
          style={{
            borderColor: prodMode === 'CONTROLLED_CANARY' ? 'var(--lg-accent)' : 'var(--lg-warning)',
            background: prodMode === 'CONTROLLED_CANARY' ? 'var(--lg-accent-soft)' : 'var(--lg-warning-soft)',
          }}
        >
          <div
            className="flex items-center gap-2 font-medium"
            style={{ color: prodMode === 'CONTROLLED_CANARY' ? 'var(--lg-accent)' : 'var(--lg-warning)' }}
          >
            {prodMode === 'CONTROLLED_CANARY' ? (
              <FlaskConical className="size-4 shrink-0" aria-hidden="true" />
            ) : (
              <Lock className="size-4 shrink-0" aria-hidden="true" />
            )}
            <span>
              {prodMode === 'CONTROLLED_CANARY'
                ? '生产受控金丝雀写模式（CONTROLLED_CANARY）：强制校验 canary_owned 账号、[QA-CANARY] 隔离标签、0 残留对账与人工确认，资金路径永久硬锁。'
                : '生产严格只读保护模式（STRICT_READONLY）：仅允许执行 L0 纯只读线上巡检，所有写入与故障注入自动拦截。'}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <select
              aria-label="生产双档模式切换"
              value={prodMode} disabled={!execute}
              onChange={(e) => void handleProdModeChange(e.target.value as ProdWriteMode)}
              className="glass-pill rounded-full px-2.5 py-1 text-xs font-medium"
            >
              <option value="STRICT_READONLY">严格只读 (STRICT_READONLY)</option>
              <option value="CONTROLLED_CANARY">受控金丝雀 (CONTROLLED_CANARY)</option>
            </select>
            <GlassButton size="sm" onClick={() => setActiveEnvName('test')}>
              <ShieldAlert className="size-3.5" aria-hidden="true" />
              <span>切回 test</span>
            </GlassButton>
          </div>
        </GlassPanel>
      )}

      <GlassModal open={execute && newOpen} title="新建待测版本" onClose={() => setNewOpen(false)}>
        <div className="space-y-3">
          <label className="block space-y-1">
            <span className="font-medium">版本号</span>
            <input
              aria-label="版本号"
              placeholder="如 v2.6.0"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              className="glass-sub w-full rounded-xl px-3 py-2"
            />
          </label>
          <label className="block space-y-1">
            <span className="font-medium">版本目标描述</span>
            <input
              aria-label="版本目标描述"
              placeholder="如 多角色隔离与限流边界回归"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className="glass-sub w-full rounded-xl px-3 py-2"
            />
          </label>
          <div className="flex justify-end gap-2">
            <GlassButton size="sm" onClick={() => setNewOpen(false)}>取消</GlassButton>
            <GlassButton variant="primary" size="sm" disabled={saving} onClick={() => void handleCreate()}>
              {saving ? '创建中…' : '确认新建'}
            </GlassButton>
          </div>
        </div>
      </GlassModal>
    </div>
  )
}
