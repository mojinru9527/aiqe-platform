import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Globe, Lock, Plus, Smartphone, Users } from 'lucide-react'
import { toast } from 'sonner'
import { createAiProvider, deleteAiProvider, fetchAiProviders, fetchAiResolve, testAiProviderConnection, updateAiProvider } from '@/api/aiConfig'
import type { QaPackSummary } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { inheritDefaultAiProvider } from '../apiKnowledge'
import { GlassBadge, GlassButton, GlassDrawer } from '../primitives'
import { useLiquidStore, type SettingsTab } from '../store'
import { DevicePoolTab } from './DevicePoolTab'
import { EnvironmentManager } from './EnvironmentManager'
import { PackSafetyAccountsTab } from './PackSafetyAccountsTab'

const TABS = [
  { id: 'envs' as SettingsTab, label: '目标环境管理', Icon: Globe },
  { id: 'devices' as SettingsTab, label: '真机设备池', Icon: Smartphone },
  { id: 'llm' as SettingsTab, label: 'AI 模型', Icon: Bot },
  { id: 'accounts' as SettingsTab, label: '账号角色池', Icon: Users },
  { id: 'safety' as SettingsTab, label: '安全红线', Icon: Lock },
]

export function ProjectSettingsDrawer({ activePack }: { activePack?: QaPackSummary }) {
  const queryClient = useQueryClient()
  const { settingsOpen, settingsTab, closeSettings, setSettingsTab } = useLiquidStore()
  const currentProjectId = useAuthStore((s) => s.currentProjectId)
  const [testingId, setTestingId] = useState<number | null>(null)
  const [addingLlm, setAddingLlm] = useState(false)
  const [llmName, setLlmName] = useState('')
  const [llmBaseUrl, setLlmBaseUrl] = useState('')
  const [llmKey, setLlmKey] = useState('')
  const [llmModel, setLlmModel] = useState('')
  const [savingLlm, setSavingLlm] = useState(false)

  const { data: providers = [] } = useQuery({
    queryKey: ['liquid-ai-providers', currentProjectId ?? 0],
    queryFn: ({ signal }) => fetchAiProviders(signal),
    enabled: settingsOpen && settingsTab === 'llm',
  })

  const { data: resolvedAi } = useQuery({
    queryKey: ['liquid-ai-resolve', currentProjectId ?? 0],
    queryFn: ({ signal }) => fetchAiResolve(signal),
    enabled: settingsOpen && settingsTab === 'llm',
  })

  const refreshAiState = () => {
    void queryClient.invalidateQueries({ queryKey: ['liquid-ai-providers'] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-ai-resolve'] })
    void queryClient.invalidateQueries({ queryKey: ['liquid-health-summary'] })
  }

  const handleTestProvider = async (id: number) => {
    setTestingId(id)
    try {
      const res = await testAiProviderConnection(id)
      refreshAiState()
      if (res.ok) toast.success(`模型真实连通验证通过（${res.latency_ms ?? 0}ms）`)
      else toast.error(res.error || '模型连通失败')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '测试连接失败')
    } finally {
      setTestingId(null)
    }
  }

  const handleSaveProvider = async () => {
    if (!llmName.trim() || !llmBaseUrl.trim() || !llmKey.trim()) {
      toast.error('请填写模型名称、Base URL 与 API Key')
      return
    }
    setSavingLlm(true)
    try {
      const created = await createAiProvider({
        name: llmName.trim(),
        provider_type: 'openai_compatible',
        api_base_url: llmBaseUrl.trim(),
        api_key: llmKey.trim(),
        default_model: llmModel.trim() || 'gpt-4o-mini',
        models: [llmModel.trim() || 'gpt-4o-mini'],
        is_default: providers.length === 0,
        enabled: true,
      })
      refreshAiState()
      setLlmName('')
      setLlmBaseUrl('')
      setLlmKey('')
      setLlmModel('')
      setAddingLlm(false)
      toast.success('AI 模型提供方已保存（密钥已加密入库）')
      await handleTestProvider(created.id)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存模型配置失败')
    } finally {
      setSavingLlm(false)
    }
  }

  return (
    <GlassDrawer
      open={settingsOpen}
      title="项目设置（收口面板）"
      subtitle="目标环境 · AI 模型 · 多端账号池 · 安全红线"
      onClose={closeSettings}
    >
      <div className="flex flex-wrap gap-1.5">
        {TABS.map(({ id, label, Icon }) => {
          const active = settingsTab === id
          return (
            <button
              key={id}
              type="button"
              onClick={() => setSettingsTab(id)}
              className="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium transition-colors"
              style={{
                background: active ? 'var(--lg-accent-soft)' : 'var(--lg-surface-subtle)',
                color: active ? 'var(--lg-accent)' : 'var(--lg-muted)',
              }}
            >
              <Icon className="size-3.5" aria-hidden="true" />
              <span>{label}</span>
            </button>
          )
        })}
      </div>

      {settingsTab === 'envs' && <EnvironmentManager />}

      {settingsTab === 'devices' && <DevicePoolTab />}

      {settingsTab === 'llm' && (
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <p className="lg-muted">配置 OpenAI 兼容模型用于 AI 用例生成与读图诊断。</p>
            <GlassButton variant="primary" size="sm" onClick={() => setAddingLlm((v) => !v)}>
              <Plus className="size-3.5" aria-hidden="true" />
              <span>{addingLlm ? '收起表单' : '新增模型'}</span>
            </GlassButton>
          </div>

          {addingLlm && (
            <div className="glass-sub space-y-2 rounded-2xl p-3.5">
              <div className="grid grid-cols-2 gap-2">
                <input aria-label="模型名称" placeholder="名称，如 DeepSeek" value={llmName} onChange={(e) => setLlmName(e.target.value)} className="glass-pill rounded-xl px-3 py-1.5 text-xs focus:outline-none" />
                <input aria-label="默认模型名" placeholder="默认模型，如 gpt-4o-mini" value={llmModel} onChange={(e) => setLlmModel(e.target.value)} className="glass-pill rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
              </div>
              <input aria-label="模型 Base URL" placeholder="https://api.openai.com/v1" value={llmBaseUrl} onChange={(e) => setLlmBaseUrl(e.target.value)} className="glass-pill w-full rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
              <input aria-label="模型 API Key" type="password" placeholder="API Key（加密存储）" value={llmKey} onChange={(e) => setLlmKey(e.target.value)} className="glass-pill w-full rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
              <div className="flex justify-end gap-2">
                <GlassButton size="sm" onClick={() => setAddingLlm(false)}>取消</GlassButton>
                <GlassButton variant="success" size="sm" disabled={savingLlm} onClick={() => void handleSaveProvider()}>
                  {savingLlm ? '保存中…' : '保存提供方'}
                </GlassButton>
              </div>
            </div>
          )}

          {resolvedAi?.configured && resolvedAi.health && (
            <div
              className="rounded-2xl px-3.5 py-2 text-xs"
              style={{
                background: resolvedAi.health.status === 'ok' ? 'var(--lg-success-soft)' : resolvedAi.health.status === 'error' ? 'var(--lg-danger-soft)' : 'var(--lg-surface-subtle)',
                color: resolvedAi.health.status === 'ok' ? 'var(--lg-success)' : resolvedAi.health.status === 'error' ? 'var(--lg-danger)' : 'var(--lg-muted)',
              }}
            >
              {resolvedAi.health.status === 'ok'
                ? `真实调用健康态：已验证连通（${resolvedAi.provider?.model || ''}）`
                : resolvedAi.health.status === 'error'
                  ? `模型异常告警：${resolvedAi.health.message || '最近一次调用失败'}`
                  : '模型已配置但本进程尚未执行连通性实测，建议点击下方「测连通」确认'}
            </div>
          )}

          {providers.length === 0 ? (
            <div className="glass-sub space-y-2.5 rounded-2xl p-4 lg-muted">
              <div>当前项目尚未配置 LLM 提供方（基础可达性与确定性巡检可照常运行）。</div>
              <GlassButton
                variant="primary"
                size="sm"
                onClick={() =>
                  void inheritDefaultAiProvider()
                    .then((res) => {
                      refreshAiState()
                      if (res.connectivity && !res.connectivity.ok) {
                        toast.warning(`已沿用 ${res.name} (${res.default_model})，但连通检测异常：${res.connectivity.error || '请检查密钥或配额'}`)
                      } else {
                        toast.success(`已沿用并验证连通：${res.name} (${res.default_model} · ${res.connectivity?.latency_ms ?? 0}ms)`)
                      }
                    })
                    .catch((err: Error) => toast.error(err.message || '沿用失败'))
                }
              >
                一键沿用平台默认模型
              </GlassButton>
            </div>
          ) : (
            providers.map((p) => {
              const isVlm = /gemini|gpt-4o|gpt-4\.1|claude|vision|vl/i.test(p.default_model || '')
              return (
                <div key={p.id} className="glass-sub flex flex-wrap items-center justify-between gap-2 rounded-2xl p-3">
                  <div>
                    <div className="flex items-center gap-1.5 font-semibold">
                      <span>{p.name}</span>
                      {p.is_default && <GlassBadge tone="accent">默认</GlassBadge>}
                      <GlassBadge tone={isVlm ? 'success' : 'neutral'}>{isVlm ? 'LLM+VLM' : 'LLM'}</GlassBadge>
                    </div>
                    <div className="mt-0.5 font-mono lg-muted">
                      {p.provider_type} · {p.default_model || '未选模型'}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    {!p.is_default && (
                      <GlassButton size="sm" onClick={() => void updateAiProvider(p.id, { is_default: true }).then(() => { refreshAiState(); toast.success('已设为默认模型') }).catch((err: Error) => toast.error(err.message))}>
                        设为默认
                      </GlassButton>
                    )}
                    <GlassButton size="sm" disabled={testingId === p.id} onClick={() => void handleTestProvider(p.id)}>
                      {testingId === p.id ? '检测中…' : '测连通'}
                    </GlassButton>
                    {(!p.is_default || providers.length === 1) && (
                      <GlassButton variant="danger" size="sm" onClick={() => void deleteAiProvider(p.id).then(() => { refreshAiState(); toast.success('已删除模型提供方') }).catch((err: Error) => toast.error(err.message))}>
                        删除
                      </GlassButton>
                    )}
                  </div>
                </div>
              )
            })
          )}
        </div>
      )}

      {settingsTab === 'accounts' && <PackSafetyAccountsTab mode="accounts" activePack={activePack} />}
      {settingsTab === 'safety' && <PackSafetyAccountsTab mode="safety" activePack={activePack} />}
    </GlassDrawer>
  )
}
