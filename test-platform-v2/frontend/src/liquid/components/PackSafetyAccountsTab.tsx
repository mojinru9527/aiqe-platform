import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Lock, Plus, Users, X } from 'lucide-react'
import { toast } from 'sonner'
import { fetchQaPackDetail, type QaPackSummary } from '@/api/qaAgent'
import { updatePackSafety } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

const PERMANENT_REDLINES = new Set(['/pay', '/payment', '/withdraw', '/refund', '/delete'])

interface Props {
  mode: 'accounts' | 'safety'
  activePack?: QaPackSummary
}

export function PackSafetyAccountsTab({ mode, activePack }: Props) {
  const queryClient = useQueryClient()
  const slug = activePack?.slug || ''
  const [newPath, setNewPath] = useState('')
  const [roleName, setRoleName] = useState('')
  const [secretHandle, setSecretHandle] = useState('')
  const [saving, setSaving] = useState(false)

  const { data: detail } = useQuery({
    queryKey: ['liquid-pack-detail', slug],
    queryFn: ({ signal }) => fetchQaPackDetail(slug, signal),
    enabled: Boolean(slug),
    retry: false,
  })

  const deniedPaths = detail?.target_boundary?.denied_paths || activePack?.target_boundary?.denied_paths || ['/pay', '/withdraw', '/refund']
  const authProfiles = detail?.auth_profiles || []

  const persistSafety = async (nextDenied: string[], nextProfiles?: Array<Record<string, unknown>>) => {
    if (!slug) {
      toast.error('请先选择或创建一个项目配置包')
      return
    }
    setSaving(true)
    try {
      await updatePackSafety(slug, {
        denied_paths: nextDenied,
        ...(nextProfiles ? { auth_profiles: nextProfiles } : {}),
      })
      void queryClient.invalidateQueries({ queryKey: ['liquid-pack-detail', slug] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-qa-packs'] })
      toast.success('配置包安全策略与角色池已持久化')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存配置失败')
    } finally {
      setSaving(false)
    }
  }

  const handleAddDeniedPath = async () => {
    const clean = newPath.trim()
    if (!clean.startsWith('/')) {
      toast.error('红线路径必须以 / 开头（例如 /billing/charge）')
      return
    }
    const next = Array.from(new Set([...deniedPaths, clean]))
    await persistSafety(next)
    setNewPath('')
  }

  const handleRemoveDeniedPath = async (target: string) => {
    const next = deniedPaths.filter((p) => p !== target)
    await persistSafety(next)
  }

  const handleAddProfile = async () => {
    const name = roleName.trim()
    if (!name) {
      toast.error('请输入角色标识（如 vip_member）')
      return
    }
    const handle = secretHandle.trim() || `${name.toUpperCase()}_TOKEN`
    const nextProfiles = [
      ...authProfiles.map((p) => ({
        name: p.name,
        kind: p.kind,
        login_url: p.login_url,
        logout_url: p.logout_url,
        cleanup_required: p.cleanup_required,
        secret_ref: p.secret_ref,
      })),
      { name, kind: 'http_login', secret_ref: `\${SECRET:${handle}}` },
    ]
    await persistSafety(deniedPaths, nextProfiles)
    setRoleName('')
    setSecretHandle('')
  }

  if (mode === 'accounts') {
    return (
      <div className="space-y-3">
        <div className="glass-sub space-y-2.5 rounded-2xl p-4">
          <div className="flex items-center gap-1.5 font-semibold">
            <Users className="size-4" aria-hidden="true" />
            <span>账号角色池（仅存环境变量句柄，绝不落明文密码）</span>
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <input
              aria-label="新增角色名"
              placeholder="角色名，如 vip_member"
              value={roleName}
              onChange={(e) => setRoleName(e.target.value)}
              className="glass-pill rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none"
            />
            <input
              aria-label="凭证环境变量句柄"
              placeholder="句柄，如 VIP_MEMBER_TOKEN"
              value={secretHandle}
              onChange={(e) => setSecretHandle(e.target.value)}
              className="glass-pill rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none"
            />
          </div>
          <div className="flex justify-end">
            <GlassButton variant="primary" size="sm" disabled={saving} onClick={() => void handleAddProfile()}>
              <Plus className="size-3.5" aria-hidden="true" />
              <span>新增角色槽位</span>
            </GlassButton>
          </div>
          <div className="space-y-1.5 pt-1">
            {authProfiles.length === 0 ? (
              <div className="lg-muted">当前配置包尚未配置自定义账号槽位。</div>
            ) : (
              authProfiles.map((p) => (
                <div key={p.name} className="glass-pill flex items-center justify-between gap-2 rounded-xl px-3 py-1.5">
                  <span className="font-mono font-semibold">{p.name}</span>
                  <div className="flex items-center gap-2">
                    <span className="lg-muted font-mono">{p.secret_ref || p.kind}</span>
                    <button
                      type="button"
                      aria-label={`移除角色-${p.name}`}
                      disabled={saving}
                      onClick={() => void persistSafety(deniedPaths, authProfiles.filter((x) => x.name !== p.name).map((x) => ({ name: x.name, kind: x.kind, login_url: x.login_url, logout_url: x.logout_url, cleanup_required: x.cleanup_required, secret_ref: x.secret_ref })))}
                      className="opacity-60 hover:opacity-100"
                      style={{ color: 'var(--lg-danger)' }}
                    >
                      <X className="size-3" aria-hidden="true" />
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="glass-sub space-y-3 rounded-2xl p-4">
      <div className="flex items-center gap-1.5 font-semibold">
        <Lock className="size-4" aria-hidden="true" />
        <span>安全红线路径（Fail-Closed 硬锁，支持随时追加）</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {deniedPaths.map((path) => {
          const locked = PERMANENT_REDLINES.has(path.toLowerCase())
          return (
            <GlassBadge key={path} tone="danger" className="gap-1">
              {locked && <Lock className="size-2.5" aria-hidden="true" />}
              <span className="font-mono">{path}</span>
              {!locked && (
                <button
                  type="button"
                  aria-label={`移除红线-${path}`}
                  disabled={saving}
                  onClick={() => void handleRemoveDeniedPath(path)}
                  className="hover:opacity-75"
                >
                  <X className="size-3" aria-hidden="true" />
                </button>
              )}
            </GlassBadge>
          )
        })}
      </div>
      <div className="flex gap-2">
        <input
          aria-label="新增安全红线路径"
          placeholder="如 /billing/charge"
          value={newPath}
          onChange={(e) => setNewPath(e.target.value)}
          className="glass-pill flex-1 rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none"
        />
        <GlassButton variant="primary" size="sm" disabled={saving} onClick={() => void handleAddDeniedPath()}>
          <Plus className="size-3.5" aria-hidden="true" />
          <span>添加红线</span>
        </GlassButton>
      </div>
      <p className="lg-muted">
        所有 Code-Act 沙盒出站请求与生产金丝雀操作均强制校验允许来源白名单与永久禁区路径。
      </p>
    </div>
  )
}
