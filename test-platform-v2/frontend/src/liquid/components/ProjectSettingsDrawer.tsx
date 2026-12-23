import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bot, Globe, Lock, Users } from 'lucide-react'
import { toast } from 'sonner'
import { fetchAiProviders, testAiProviderConnection } from '@/api/aiConfig'
import type { QaPackSummary } from '@/api/qaAgent'
import { GlassBadge, GlassButton, GlassDrawer } from '../primitives'
import { useLiquidStore, type SettingsTab } from '../store'
import { EnvironmentManager } from './EnvironmentManager'

const TABS = [
  { id: 'envs' as SettingsTab, label: '目标环境管理', Icon: Globe },
  { id: 'llm' as SettingsTab, label: 'AI 模型', Icon: Bot },
  { id: 'accounts' as SettingsTab, label: '账号角色池', Icon: Users },
  { id: 'safety' as SettingsTab, label: '安全红线', Icon: Lock },
]

export function ProjectSettingsDrawer({ activePack }: { activePack?: QaPackSummary }) {
  const { settingsOpen, settingsTab, closeSettings, setSettingsTab } = useLiquidStore()
  const [testingId, setTestingId] = useState<number | null>(null)

  const { data: providers = [] } = useQuery({
    queryKey: ['liquid-ai-providers'],
    queryFn: ({ signal }) => fetchAiProviders(signal),
    enabled: settingsOpen && settingsTab === 'llm',
  })

  const handleTestProvider = async (id: number) => {
    setTestingId(id)
    try {
      const res = await testAiProviderConnection(id)
      if (res.ok) toast.success(`模型连通成功（${res.latency_ms ?? 0}ms）`)
      else toast.error(res.error || '模型连通失败')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '测试连接失败')
    } finally {
      setTestingId(null)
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

      {settingsTab === 'llm' && (
        <div className="space-y-2.5">
          {providers.length === 0 ? (
            <div className="glass-sub rounded-2xl p-4 lg-muted">
              当前项目尚未配置 LLM 提供方（确定性巡检与回归可照常运行）。
            </div>
          ) : (
            providers.map((p) => (
              <div key={p.id} className="glass-sub flex items-center justify-between gap-2 rounded-2xl p-3">
                <div>
                  <div className="flex items-center gap-2 font-semibold">
                    <span>{p.name}</span>
                    {p.is_default && <GlassBadge tone="accent">默认</GlassBadge>}
                  </div>
                  <div className="mt-0.5 font-mono lg-muted">
                    {p.provider_type} · {p.default_model || '未选模型'}
                  </div>
                </div>
                <GlassButton
                  size="sm"
                  disabled={testingId === p.id}
                  onClick={() => void handleTestProvider(p.id)}
                >
                  {testingId === p.id ? '检测中…' : '测连通'}
                </GlassButton>
              </div>
            ))
          )}
        </div>
      )}

      {settingsTab === 'accounts' && (
        <div className="glass-sub space-y-2 rounded-2xl p-4">
          <div className="flex items-center gap-1.5 font-semibold">
            <Users className="size-4" aria-hidden="true" />
            <span>账号角色池（仅存环境变量句柄，绝不落明文密码）</span>
          </div>
          <p className="lg-muted">
            当前配置包：<span className="font-mono">{activePack?.slug || '未选择'}</span>。支持声明{' '}
            <code className="font-mono">canary_owned: true</code> 专用于生产金丝雀受控写入。
          </p>
          <div className="flex flex-wrap gap-1.5 pt-1">
            {(activePack?.platforms || ['web', 'api']).map((pf) => (
              <GlassBadge key={pf} tone="accent">{pf}</GlassBadge>
            ))}
          </div>
        </div>
      )}

      {settingsTab === 'safety' && (
        <div className="glass-sub space-y-2.5 rounded-2xl p-4">
          <div className="flex items-center gap-1.5 font-semibold">
            <Lock className="size-4" aria-hidden="true" />
            <span>平台永久安全红线（Fail-Closed 硬锁）</span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {(activePack?.target_boundary?.denied_paths || ['/pay', '/withdraw', '/refund', '/drop']).map((path) => (
              <GlassBadge key={path} tone="danger">{path}</GlassBadge>
            ))}
          </div>
          <p className="lg-muted">
            所有 Code-Act 沙箱出站请求与生产金丝雀操作均强制校验允许来源白名单与永久禁区路径。
          </p>
        </div>
      )}
    </GlassDrawer>
  )
}
