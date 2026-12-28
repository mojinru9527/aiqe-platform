import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Plus, RefreshCw, Smartphone } from 'lucide-react'
import { toast } from 'sonner'
import { listQaDevices, probeQaDevice, registerRemoteQaDevice } from '../apiRuns'
import { GlassBadge, GlassButton } from '../primitives'

const STATUS_TONE: Record<string, 'success' | 'warning' | 'danger' | 'neutral'> = {
  ready: 'success',
  busy: 'warning',
  needs_setup: 'warning',
  offline: 'neutral',
}

export function DevicePoolTab() {
  const queryClient = useQueryClient()
  const [probingId, setProbingId] = useState('')
  const [adding, setAdding] = useState(false)
  const [deviceId, setDeviceId] = useState('')
  const [platform, setPlatform] = useState<'android' | 'ios'>('android')
  const [remoteUrl, setRemoteUrl] = useState('')
  const [model, setModel] = useState('')
  const [saving, setSaving] = useState(false)

  const { data, isFetching, refetch } = useQuery({
    queryKey: ['liquid-qa-devices'],
    queryFn: () => listQaDevices(),
    retry: false,
  })

  const devices = data?.devices || []

  const handleProbe = async (id: string) => {
    setProbingId(id)
    try {
      const res = await probeQaDevice(id)
      const ok = Boolean(res.ok || res.status === 'PASS' || res.status === 'ready')
      if (ok) toast.success(`设备 ${id} 探活成功`)
      else toast.warning(`设备 ${id} 状态：${String(res.reason || res.status || '不可用')}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '设备探活失败')
    } finally {
      setProbingId('')
    }
  }

  const handleRegister = async () => {
    if (!deviceId.trim() || !remoteUrl.trim()) {
      toast.error('请填写设备 ID 与远程 WebDriver URL')
      return
    }
    setSaving(true)
    try {
      await registerRemoteQaDevice({
        device_id: deviceId.trim(),
        platform,
        remote_url: remoteUrl.trim(),
        model: model.trim() || undefined,
      })
      void queryClient.invalidateQueries({ queryKey: ['liquid-qa-devices'] })
      setDeviceId('')
      setRemoteUrl('')
      setModel('')
      setAdding(false)
      toast.success('远程真机节点已注册')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '注册远程真机失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="lg-muted">管理本地 USB 与远程 WebDriver Android / iOS 真机节点。</span>
        <div className="flex items-center gap-1.5">
          <GlassButton size="sm" disabled={isFetching} onClick={() => void refetch()}>
            <RefreshCw className="size-3.5" aria-hidden="true" />
            <span>刷新设备</span>
          </GlassButton>
          <GlassButton variant="primary" size="sm" onClick={() => setAdding((v) => !v)}>
            <Plus className="size-3.5" aria-hidden="true" />
            <span>{adding ? '收起' : '注册远程真机'}</span>
          </GlassButton>
        </div>
      </div>

      {adding && (
        <div className="glass-sub space-y-2 rounded-2xl p-3.5">
          <div className="grid grid-cols-2 gap-2">
            <input aria-label="远程设备 ID" placeholder="设备 ID，如 remote-android-1" value={deviceId} onChange={(e) => setDeviceId(e.target.value)} className="glass-pill rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
            <select aria-label="设备平台" value={platform} onChange={(e) => setPlatform(e.target.value as 'android' | 'ios')} className="glass-pill rounded-xl px-3 py-1.5 text-xs focus:outline-none">
              <option value="android">Android (Chrome)</option>
              <option value="ios">iOS (Safari)</option>
            </select>
          </div>
          <input aria-label="设备型号" placeholder="型号（可选），如 Pixel 8" value={model} onChange={(e) => setModel(e.target.value)} className="glass-pill w-full rounded-xl px-3 py-1.5 text-xs focus:outline-none" />
          <input aria-label="远程 WebDriver URL" placeholder="https://wd.example.test:4444" value={remoteUrl} onChange={(e) => setRemoteUrl(e.target.value)} className="glass-pill w-full rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none" />
          <div className="flex justify-end gap-2">
            <GlassButton size="sm" onClick={() => setAdding(false)}>取消</GlassButton>
            <GlassButton variant="success" size="sm" disabled={saving} onClick={() => void handleRegister()}>
              {saving ? '注册中…' : '保存节点'}
            </GlassButton>
          </div>
        </div>
      )}

      <div className="glass-sub flex items-center justify-between gap-2 rounded-2xl p-3">
        <div>
          <div className="flex items-center gap-2 font-semibold">
            <span>Desktop Playwright Chromium</span>
            <GlassBadge tone="success">ready</GlassBadge>
          </div>
          <div className="lg-muted mt-0.5 font-mono">desktop_chromium · 桌面默认引擎</div>
        </div>
      </div>

      {devices.length === 0 ? (
        <div className="glass-sub flex items-center gap-2 rounded-2xl p-4 lg-muted">
          <Smartphone className="size-4 shrink-0" aria-hidden="true" />
          <span>暂未检测到在线 Android / iOS 真机。请连接 USB 开启调试，或点击右上角注册远程 WebDriver 节点。</span>
        </div>
      ) : (
        devices.map((d) => (
          <div key={d.device_id} className="glass-sub space-y-1.5 rounded-2xl p-3">
            <div className="flex items-center justify-between gap-2">
              <div>
                <div className="flex items-center gap-2 font-semibold">
                  <span>{d.model || d.device_id}</span>
                  <GlassBadge tone={STATUS_TONE[d.status] || 'neutral'}>{d.status}</GlassBadge>
                </div>
                <div className="lg-muted mt-0.5 font-mono">
                  {d.platform} · {d.browser_name || 'browser'} {d.os_version || ''} · {d.device_id}
                </div>
              </div>
              <GlassButton size="sm" disabled={probingId === d.device_id} onClick={() => void handleProbe(d.device_id)}>
                {probingId === d.device_id ? '探活中…' : '探活'}
              </GlassButton>
            </div>
            {d.status !== 'ready' && d.setup_hints && d.setup_hints.length > 0 && (
              <div className="lg-muted rounded-xl px-2.5 py-1.5" style={{ background: 'var(--lg-warning-soft)' }}>
                {d.setup_hints[0]}
              </div>
            )}
          </div>
        ))
      )}
    </div>
  )
}
