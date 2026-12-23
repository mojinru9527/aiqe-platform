import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Lock, Plus } from 'lucide-react'
import { toast } from 'sonner'
import {
  createEnvironment,
  deleteEnvironment,
  fetchEnvironments,
  updateEnvironment,
} from '@/api/environment'
import type { Environment } from '@/types'
import { runOnboardingPreflight } from '../api'
import { GlassBadge, GlassButton } from '../primitives'
import { useLiquidStore, type ProdWriteMode } from '../store'

interface EnvFormState {
  id?: number
  name: string
  env_type: 'test' | 'staging' | 'prod'
  base_url: string
  description: string
}

const EMPTY_FORM: EnvFormState = { name: '', env_type: 'test', base_url: '', description: '' }

export function EnvironmentManager() {
  const queryClient = useQueryClient()
  const { activePackSlug, prodWriteModes, setProdWriteMode } = useLiquidStore()
  const [form, setForm] = useState<EnvFormState>(EMPTY_FORM)
  const [editing, setEditing] = useState(false)
  const [probeStatus, setProbeStatus] = useState<Record<string, { ok: boolean; label: string }>>({})

  const { data: envs = [], isLoading } = useQuery({
    queryKey: ['liquid-environments'],
    queryFn: ({ signal }) => fetchEnvironments(signal),
  })

  const saveMutation = useMutation({
    mutationFn: async (payload: EnvFormState) => {
      if (payload.id) {
        return updateEnvironment(payload.id, {
          name: payload.name,
          env_type: payload.env_type,
          base_url: payload.base_url,
          description: payload.description,
        })
      }
      return createEnvironment({
        name: payload.name,
        env_type: payload.env_type,
        base_url: payload.base_url,
        description: payload.description,
      })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['liquid-environments'] })
      setForm(EMPTY_FORM)
      setEditing(false)
      toast.success('目标环境已保存')
    },
    onError: (err: Error) => toast.error(err.message || '保存环境失败'),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: number) => deleteEnvironment(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['liquid-environments'] })
      toast.success('目标环境已删除')
    },
    onError: (err: Error) => toast.error(err.message || '删除环境失败'),
  })

  const modeMutation = useMutation({
    mutationFn: ({ id, mode }: { id: number; mode: ProdWriteMode }) =>
      updateEnvironment(id, { prod_write_mode: mode }),
    onSuccess: (_res, vars) => {
      setProdWriteMode(`${activePackSlug}:${vars.id}`, vars.mode)
      void queryClient.invalidateQueries({ queryKey: ['liquid-environments'] })
      toast.success(`生产写策略已持久化：${vars.mode}`)
    },
    onError: (err: Error) => toast.error(err.message || '更新生产写策略失败'),
  })

  const testConnectivity = async (env: Environment) => {
    const key = String(env.id)
    setProbeStatus((prev) => ({ ...prev, [key]: { ok: true, label: '检测中…' } }))
    try {
      const res = await runOnboardingPreflight({
        pack_slug: activePackSlug,
        environment: env.env_type || 'test',
        urls: env.base_url ? { web_url: env.base_url } : undefined,
        denied_paths: ['/pay', '/withdraw', '/refund'],
      })
      setProbeStatus((prev) => ({ ...prev, [key]: { ok: res.ok, label: res.ok ? '可达' : res.status } }))
    } catch {
      setProbeStatus((prev) => ({ ...prev, [key]: { ok: false, label: '连通异常' } }))
    }
  }

  const startEdit = (env: Environment) => {
    const rawType = env.env_type === 'prod' || env.is_production ? 'prod' : env.env_type === 'staging' ? 'staging' : 'test'
    setForm({
      id: env.id,
      name: env.name,
      env_type: rawType,
      base_url: env.base_url || '',
      description: env.description || '',
    })
    setEditing(true)
  }

  const handleSubmit = () => {
    if (!form.name.trim() || !form.base_url.trim()) {
      toast.error('请填写环境名称与目标 URL')
      return
    }
    saveMutation.mutate(form)
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <p className="lg-muted">管理测试 / 预发 / 生产目标环境，并切换生产双档写保护策略。</p>
        <GlassButton
          variant="primary"
          size="sm"
          onClick={() => {
            setForm(EMPTY_FORM)
            setEditing((v) => !v)
          }}
        >
          <Plus className="size-3.5" aria-hidden="true" />
          <span>{editing ? '收起表单' : '新增环境'}</span>
        </GlassButton>
      </div>

      {editing && (
        <div className="glass-sub space-y-2.5 rounded-2xl p-3.5">
          <div className="grid grid-cols-2 gap-2">
            <input
              aria-label="环境名称"
              placeholder="如 Test / Pre / Prod"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              className="glass-pill rounded-xl px-3 py-1.5 text-xs focus:outline-none"
            />
            <select
              aria-label="环境类型"
              value={form.env_type}
              onChange={(e) => setForm({ ...form, env_type: e.target.value as EnvFormState['env_type'] })}
              className="glass-pill rounded-xl px-3 py-1.5 text-xs focus:outline-none"
            >
              <option value="test">Test 测试环境</option>
              <option value="staging">Staging 预发环境</option>
              <option value="prod">Production 生产环境</option>
            </select>
          </div>
          <input
            aria-label="目标 URL"
            placeholder="https://staging.example.org"
            value={form.base_url}
            onChange={(e) => setForm({ ...form, base_url: e.target.value })}
            className="glass-pill w-full rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none"
          />
          <div className="flex justify-end gap-2">
            <GlassButton size="sm" onClick={() => setEditing(false)}>取消</GlassButton>
            <GlassButton variant="success" size="sm" onClick={handleSubmit} disabled={saveMutation.isPending}>
              {form.id ? '更新环境' : '保存新增'}
            </GlassButton>
          </div>
        </div>
      )}

      {isLoading ? (
        <div className="glass-sub rounded-2xl p-4 text-center lg-muted">正在加载目标环境…</div>
      ) : envs.length === 0 ? (
        <div className="glass-sub rounded-2xl p-4 text-center lg-muted">暂无已配置环境，请点击右上角新增环境。</div>
      ) : (
        <div className="space-y-2">
          {envs.map((env) => {
            const isProd = Boolean(env.is_production || env.env_type === 'prod')
            const modeKey = `${activePackSlug}:${env.id}`
            const prodMode: ProdWriteMode = env.prod_write_mode || prodWriteModes[modeKey] || 'STRICT_READONLY'
            const probe = probeStatus[String(env.id)]
            return (
              <div key={env.id} className="glass-sub space-y-2 rounded-2xl p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold">{env.name}</span>
                    <GlassBadge tone={isProd ? 'warning' : 'success'}>
                      {isProd && <Lock className="size-3" aria-hidden="true" />}
                      <span>{isProd ? '生产环境' : env.env_type || 'test'}</span>
                    </GlassBadge>
                    {probe && <GlassBadge tone={probe.ok ? 'success' : 'danger'}>{probe.label}</GlassBadge>}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <GlassButton size="sm" onClick={() => void testConnectivity(env)}>测连通</GlassButton>
                    <GlassButton size="sm" onClick={() => startEdit(env)}>编辑</GlassButton>
                    <GlassButton size="sm" onClick={() => deleteMutation.mutate(env.id)}>删除</GlassButton>
                  </div>
                </div>
                <div className="font-mono lg-muted">{env.base_url || '未配置 URL'}</div>
                {isProd && (
                  <div
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl px-2.5 py-2"
                    style={{ background: 'var(--lg-warning-soft)' }}
                  >
                    <span className="font-medium" style={{ color: 'var(--lg-warning)' }}>生产写策略：</span>
                    <select
                      aria-label={`生产写策略-${env.name}`}
                      value={prodMode}
                      onChange={(e) => modeMutation.mutate({ id: env.id, mode: e.target.value as ProdWriteMode })}
                      className="glass-pill rounded-full px-2.5 py-1 text-xs font-medium"
                    >
                      <option value="STRICT_READONLY">STRICT_READONLY（严格只读）</option>
                      <option value="CONTROLLED_CANARY">CONTROLLED_CANARY（金丝雀受控写+0残留）</option>
                    </select>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
