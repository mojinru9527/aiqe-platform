import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { KeyRound, Lock, Plus, Unlock, Users, X } from 'lucide-react'
import { toast } from 'sonner'
import { fetchQaPackDetail, unlockQaAccount, type QaPackSummary } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { updatePackSafety } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

const PERMANENT_REDLINES = new Set(['/pay', '/payment', '/withdraw', '/refund', '/delete'])

interface Props {
  mode: 'accounts' | 'safety'
  activePack?: QaPackSummary
}

export function PackSafetyAccountsTab({ mode, activePack }: Props) {
  const queryClient = useQueryClient()
  const currentProjectId = useAuthStore((s) => s.currentProjectId)
  const slug = activePack?.slug || ''
  const [newPath, setNewPath] = useState('')
  const [roleName, setRoleName] = useState('')
  const [authKind, setAuthKind] = useState<'bearer' | 'cookie' | 'http_login'>('bearer')
  const [secretHandle, setSecretHandle] = useState('')
  const [secretValue, setSecretValue] = useState('')
  const [username, setUsername] = useState('')
  const [loginUrl, setLoginUrl] = useState('')
  const [saving, setSaving] = useState(false)

  const { data: detail } = useQuery({
    queryKey: ['liquid-pack-detail', currentProjectId ?? 0, slug],
    queryFn: ({ signal }) => fetchQaPackDetail(slug, signal),
    enabled: Boolean(slug),
    retry: false,
  })

  const deniedPaths = detail?.target_boundary?.denied_paths || activePack?.target_boundary?.denied_paths || ['/pay', '/withdraw', '/refund']
  const authProfiles = detail?.auth_profiles || []
  const configuredSecrets = new Set(detail?.configured_secret_keys || [])
  const leases = detail?.account_leases || []

  const persistSafety = async (
    nextDenied: string[],
    nextProfiles?: Array<Record<string, unknown>>,
    secretValues?: Record<string, string>,
  ) => {
    if (!slug) {
      toast.error('请先选择或创建一个项目配置包')
      return
    }
    setSaving(true)
    try {
      await updatePackSafety(slug, {
        denied_paths: nextDenied,
        ...(nextProfiles ? { auth_profiles: nextProfiles } : {}),
        ...(secretValues ? { secret_values: secretValues } : {}),
      })
      void queryClient.invalidateQueries({ queryKey: ['liquid-pack-detail'] })
      void queryClient.invalidateQueries({ queryKey: ['liquid-qa-packs'] })
      toast.success('配置包安全策略、角色池与加密凭证已持久化')
      return true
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
    if (!(await persistSafety(Array.from(new Set([...deniedPaths, clean]))))) return
    setNewPath('')
  }

  const handleRemoveDeniedPath = async (target: string) => {
    await persistSafety(deniedPaths.filter((p) => p !== target))
  }

  const handleAddProfile = async () => {
    const name = roleName.trim()
    if (!name) {
      toast.error('请输入角色标识（如 vip_member）')
      return
    }
    if (authKind === 'http_login' && (!username.trim() || !loginUrl.trim())) {
      toast.error('请填写登录接口和用户名')
      return
    }
    const handle = (secretHandle.trim() || `${name.toUpperCase()}_TOKEN`).replace(/[^A-Za-z0-9_]/g, '_')
    const sref = `\${SECRET:${handle}}`
    const profileObj: Record<string, unknown> =
      authKind === 'cookie'
        ? { name, kind: 'cookie_state', secret_ref: sref, headers: { Cookie: sref } }
        : authKind === 'bearer'
          ? { name, kind: 'http_login', secret_ref: sref, headers: { Authorization: `Bearer ${sref}` } }
          : { name, kind: 'http_login', login_url: loginUrl.trim(), payload_template: { username: username.trim(), password: sref }, secret_ref: sref, token_path: 'data.token', token_prefix: 'Bearer ' }
    const kept = authProfiles.filter((p) => p.name !== name).map((p) => ({ ...p }))
    const secretsPayload = secretValue.trim() ? { [handle]: secretValue.trim() } : undefined
    if (!(await persistSafety(deniedPaths, [...kept, profileObj], secretsPayload))) return
    setUsername('')
    setRoleName('')
    setSecretHandle('')
    setSecretValue('')
    setLoginUrl('')
  }

  const handleUnlockLease = async (leaseId: string) => {
    try {
      await unlockQaAccount(leaseId, 'UI 手动解除隔离恢复可用')
      void queryClient.invalidateQueries({ queryKey: ['liquid-pack-detail'] })
      toast.success('账号槽位已解除隔离')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '解锁失败')
    }
  }

  if (mode === 'accounts') {
    return (
      <div className="space-y-3">
        <div className="glass-sub space-y-2.5 rounded-2xl p-4">
          <div className="flex items-center gap-1.5 font-semibold">
            <Users className="size-4" aria-hidden="true" />
            <span>多角色账号与加密凭证池（AES 加密落库，免改服务器 .env）</span>
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <input aria-label="新增角色名" placeholder="角色名，如 vip_member" value={roleName} onChange={(e) => setRoleName(e.target.value)} className="glass-pill rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
            <select aria-label="认证注入方式" value={authKind} onChange={(e) => setAuthKind(e.target.value as 'bearer' | 'cookie' | 'http_login')} className="glass-pill rounded-xl px-3 py-1.5 text-xs focus:outline-none">
              <option value="bearer">Bearer Token 头注入</option>
              <option value="cookie">Cookie 登录态注入</option>
              <option value="http_login">HTTP 登录接口换 Token</option>
            </select>
            <input aria-label="凭证环境变量句柄" placeholder="句柄，如 VIP_MEMBER_TOKEN" value={secretHandle} onChange={(e) => setSecretHandle(e.target.value)} className="glass-pill rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
          </div>
          {authKind === 'http_login' && (
            <div className="grid gap-2 sm:grid-cols-2">
              <input aria-label="登录用户名" placeholder="登录用户名" value={username} onChange={(e) => setUsername(e.target.value)} className="glass-pill w-full rounded-xl px-3 py-1.5 text-xs focus:outline-none" />
              <input aria-label="登录接口 URL" placeholder="登录接口 URL，如 https://api.example.com/v1/login" value={loginUrl} onChange={(e) => setLoginUrl(e.target.value)} className="glass-pill w-full rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <input aria-label="加密凭证值" type="password" placeholder="填入密码、Token 或 Cookie 值（服务端 AES 加密保存并自动注册账号池，可留空走环境变量）" value={secretValue} onChange={(e) => setSecretValue(e.target.value)} className="glass-pill min-w-[220px] flex-1 rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
            <GlassButton variant="primary" size="sm" disabled={saving} onClick={() => void handleAddProfile()}>
              <Plus className="size-3.5" aria-hidden="true" />
              <span>保存角色与凭证</span>
            </GlassButton>
          </div>
          <div className="space-y-1.5 pt-1">
            {authProfiles.length === 0 ? (
              <div className="lg-muted">当前配置包尚未配置自定义账号槽位。</div>
            ) : (
              authProfiles.map((p) => {
                const key = (p.secret_ref || '').replace('${SECRET:', '').replace(/}$/, '').trim()
                const hasKey = Boolean(key && configuredSecrets.has(key))
                const lease = leases.find((l) => l.role === p.name || l.secret_ref === p.secret_ref)
                return (
                  <div key={p.name} className="glass-pill flex flex-wrap items-center justify-between gap-2 rounded-xl px-3 py-1.5">
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono font-semibold">{p.name}</span>
                      <GlassBadge tone={hasKey ? 'success' : 'warning'}>
                        <KeyRound className="size-2.5" aria-hidden="true" />
                        <span>{hasKey ? '已加密配置' : '待填凭证'}</span>
                      </GlassBadge>
                      {lease && <GlassBadge tone={lease.status === 'FREE' ? 'success' : 'danger'}>租约:{lease.status}</GlassBadge>}
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="lg-muted font-mono">{p.secret_ref || p.kind}</span>
                      {lease && lease.status !== 'FREE' && (
                        <button type="button" onClick={() => void handleUnlockLease(lease.id)} className="inline-flex items-center gap-0.5 text-xs font-medium" style={{ color: 'var(--lg-accent)' }}>
                          <Unlock className="size-3" aria-hidden="true" /><span>解锁</span>
                        </button>
                      )}
                      <button
                        type="button"
                        aria-label={`移除角色-${p.name}`}
                        disabled={saving}
                        onClick={() => void persistSafety(deniedPaths, authProfiles.filter((x) => x.name !== p.name).map((x) => ({ ...x })), key ? { [key]: '__DELETE__' } : undefined)}
                        className="opacity-60 hover:opacity-100"
                        style={{ color: 'var(--lg-danger)' }}
                      >
                        <X className="size-3" aria-hidden="true" />
                      </button>
                    </div>
                  </div>
                )
              })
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
