import { Bell, Save } from 'lucide-react'
import { GlassButton } from '../primitives'

interface Props {
  channel: 'webhook' | 'feishu' | 'dingtalk' | 'slack'
  webhook: string
  notifyFailOnly: boolean
  saving: boolean
  onChannelChange: (v: 'webhook' | 'feishu' | 'dingtalk' | 'slack') => void
  onWebhookChange: (v: string) => void
  onNotifyFailOnlyChange: (v: boolean) => void
  onSave: () => void
}

export function AlertWebhookBar({
  channel,
  webhook,
  notifyFailOnly,
  saving,
  onChannelChange,
  onWebhookChange,
  onNotifyFailOnlyChange,
  onSave,
}: Props) {
  return (
    <div
      className="flex flex-wrap items-center gap-2 border-t pt-3"
      style={{ borderColor: 'var(--lg-border-outer)' }}
    >
      <Bell className="size-4 shrink-0" style={{ color: 'var(--lg-warning)' }} aria-hidden="true" />
      <select
        aria-label="群告警通道"
        value={channel}
        onChange={(e) => onChannelChange(e.target.value as Props['channel'])}
        className="glass-pill rounded-full px-3 py-1.5 text-xs"
      >
        <option value="webhook">通用 Webhook</option>
        <option value="feishu">飞书机器人</option>
        <option value="dingtalk">钉钉机器人</option>
        <option value="slack">Slack</option>
      </select>
      <input
        aria-label="群告警 Webhook 地址"
        placeholder="https://open.example.com/hook/qa-alert"
        value={webhook}
        onChange={(e) => onWebhookChange(e.target.value)}
        className="glass-sub min-w-[220px] flex-1 rounded-full px-3 py-1.5 font-mono text-xs focus:outline-none"
      />
      <label className="inline-flex cursor-pointer items-center gap-1.5">
        <input
          type="checkbox"
          checked={notifyFailOnly}
          onChange={(e) => onNotifyFailOnlyChange(e.target.checked)}
        />
        <span>仅失败告警</span>
      </label>
      <GlassButton size="sm" disabled={saving} onClick={onSave}>
        <Save className="size-3.5" aria-hidden="true" />
        <span>保存告警配置</span>
      </GlassButton>
    </div>
  )
}
