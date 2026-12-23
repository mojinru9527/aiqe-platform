import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Badge, Button, Card, CardContent } from '@/ui'
import { CheckCircle2, RefreshCw, Wifi } from '@/lib/icons'
import {
  fetchQaMobileDevices,
  probeQaMobileDevice,
  type QaMobileDevice,
  type QaMobileDeviceList,
} from '@/api/qaAgent'

interface Props {
  values: string[]
  onChange: (deviceIds: string[]) => void
  testUrl?: string
}

function statusVariant(status: string): 'default' | 'secondary' | 'destructive' | 'outline' {
  if (status === 'ready') return 'default'
  if (status === 'busy') return 'secondary'
  if (status === 'needs_setup') return 'outline'
  return 'destructive'
}

function statusLabel(status: string): string {
  if (status === 'ready') return '真机就绪'
  if (status === 'busy') return '执行占用中'
  if (status === 'needs_setup') return '待授权/配置'
  return '离线'
}

export default function MobileDeviceSelector({ values, onChange, testUrl }: Props) {
  const [data, setData] = useState<QaMobileDeviceList | null>(null)
  const [loading, setLoading] = useState(false)
  const [probingId, setProbingId] = useState<string | null>(null)

  const loadDevices = useCallback(async () => {
    setLoading(true)
    try {
      const res = await fetchQaMobileDevices()
      // Keep the desktop fallback when discovery returns an empty or partial payload.
      setData(res?.desktop_client && Array.isArray(res.devices) ? res : null)
    } catch {
      // Keep desktop default available even when device discovery fails
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadDevices()
  }, [loadDevices])

  const toggleClient = (deviceId: string) => {
    const exists = values.includes(deviceId)
    if (exists) {
      if (values.length <= 1) return // always keep at least one client selected
      onChange(values.filter((v) => v !== deviceId))
    } else {
      onChange([...values, deviceId])
    }
  }

  const handleProbe = async (device: QaMobileDevice) => {
    setProbingId(device.device_id)
    try {
      const res = await probeQaMobileDevice(device.device_id, testUrl || 'about:blank')
      if (res.ok) {
        toast.success(`${device.model} (${device.browser_name}) 探活成功 (${res.elapsed_ms ?? 0}ms)`)
      } else {
        toast.error(res.message || '真机探活失败')
      }
      await loadDevices()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '真机探活异常')
    } finally {
      setProbingId(null)
    }
  }

  const allClients: QaMobileDevice[] = data
    ? [data.desktop_client, ...data.devices]
    : [
        {
          device_id: 'desktop_chromium',
          platform: 'desktop',
          client_kind: 'desktop_chromium',
          browser_name: 'Chromium',
          model: 'Desktop Playwright Chromium',
          status: 'ready',
          real_device: false,
        },
      ]

  const selectedDevices = allClients.filter((d) => values.includes(d.device_id))
  const activeHints = selectedDevices.flatMap((d) =>
    d.real_device && d.setup_hints ? d.setup_hints.map((h) => `[${d.model}] ${h}`) : [],
  )

  return (
    <Card className="border-dashed">
      <CardContent className="pt-4 pb-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-sm font-medium flex-wrap">
            <Wifi className="h-4 w-4 text-primary" />
            <span>执行客户端（支持多选矩阵：桌面 / 本地移动真机 Chrome & Safari）</span>
            <Badge variant="outline" className="text-xs">
              已选 {values.length} 端
            </Badge>
            {data?.summary && (
              <Badge variant="secondary" className="text-xs">
                在线真机 {data.summary.total} 台（Android {data.summary.android} / iOS {data.summary.ios}）
              </Badge>
            )}
          </div>
          <Button type="button" size="sm" variant="outline" onClick={() => void loadDevices()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 mr-1 ${loading ? 'animate-spin' : ''}`} />
            刷新真机
          </Button>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
          {allClients.map((dev) => {
            const active = values.includes(dev.device_id)
            return (
              <div
                key={dev.device_id}
                role="button"
                tabIndex={0}
                onClick={() => toggleClient(dev.device_id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') toggleClient(dev.device_id)
                }}
                className={`rounded-md border p-2.5 text-left transition cursor-pointer ${
                  active ? 'border-primary bg-primary/5 ring-1 ring-primary' : 'border-border hover:bg-muted/40'
                }`}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <span className="text-xs font-semibold truncate flex items-center gap-1">
                    {active && <CheckCircle2 className="h-3.5 w-3.5 text-primary shrink-0" />}
                    {dev.real_device ? `${dev.brand ? `${dev.brand} ` : ''}${dev.model}` : '桌面浏览器 (Playwright)'}
                  </span>
                  <Badge variant={statusVariant(dev.status)} className="text-[10px] shrink-0">
                    {dev.real_device ? statusLabel(dev.status) : '默认可用'}
                  </Badge>
                </div>
                <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
                  <span className="truncate">
                    {dev.browser_name} {dev.browser_version || ''} · {dev.os_version || dev.platform}
                  </span>
                  {dev.real_device && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 px-2 text-[11px]"
                      disabled={probingId === dev.device_id}
                      onClick={(e) => {
                        e.stopPropagation()
                        void handleProbe(dev)
                      }}
                    >
                      {probingId === dev.device_id ? '探活中...' : '探活'}
                    </Button>
                  )}
                </div>
              </div>
            )
          })}
        </div>

        {activeHints.length > 0 && (
          <div className="rounded bg-muted/40 border border-border px-3 py-2 text-xs text-muted-foreground space-y-1">
            {activeHints.map((hint, idx) => (
              <div key={idx}>{hint}</div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
