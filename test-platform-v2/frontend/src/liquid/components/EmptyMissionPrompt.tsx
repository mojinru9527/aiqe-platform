import { useProjectActions } from '../projectAccess'
import { useRef, useState, type ChangeEvent, type KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { ArrowUp, Paperclip, X } from 'lucide-react'
import { fetchQaPacks } from '@/api/qaAgent'
import { useAuthStore } from '@/stores/auth'
import { BusinessPreview } from './BusinessReport'
import { listQaDevices } from '../apiRuns'
import { useLiquidStore } from '../store'

const STARTER_PROMPTS = [
  '验证核心页面主流程与视觉布局',
  '核验多角色权限隔离与接口契约',
  '移动端 H5 窄屏与多语言 RTL 检查',
]

interface AttachmentChip {
  filename: string
  excerpt: string
}

interface Props {
  submitting: boolean
  onSubmit: (payload: {
    instruction: string
    environment: string
    client_targets: string[]
    attachments: Array<Record<string, unknown>>
  }) => Promise<boolean> | boolean | void
}

export function EmptyMissionPrompt({ submitting, onSubmit }: Props) {
  const { onboard } = useProjectActions()
  const openOnboarding = useLiquidStore(s => s.openOnboarding)
  const { activeScope, activePackSlug, activeEnvName, activeVersionId, setActiveEnvName } = useLiquidStore()
  const currentProjectId = useAuthStore((s) => s.currentProjectId)
  const [prompt, setPrompt] = useState('')
  const [targets, setTargets] = useState<string[]>(['desktop_chromium'])
  const [attachments, setAttachments] = useState<AttachmentChip[]>([])
  const fileRef = useRef<HTMLInputElement | null>(null)

  const { data: packs = [] } = useQuery({
    queryKey: ['liquid-qa-packs', activeScope],
    queryFn: ({ signal }) => fetchQaPacks(signal),
    enabled: Boolean(currentProjectId),
    retry: false,
  })
  const activePack = packs.find((p) => p.slug === activePackSlug)
  const envEntries = Object.entries(activePack?.environments || {})

  const { data: deviceData } = useQuery({
    queryKey: ['liquid-qa-devices'],
    queryFn: () => listQaDevices(),
    enabled: Boolean(currentProjectId),
    retry: false,
  })

  const readyDevices = (deviceData?.devices || []).filter((d) => d.status === 'ready')

  const toggleTarget = (id: string) => {
    setTargets((prev) => (prev.includes(id) ? (prev.length > 1 ? prev.filter((x) => x !== id) : prev) : [...prev, id]))
  }

  const handleAttachFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    const text = file.size > 48000 ? '' : await file.text()
    if (attachments.length >= 5 || text.length + attachments.reduce((n, a) => n + a.excerpt.length, 0) > 12000 || file.size > 48000) {
      toast.error('最多 5 份附件，合计不超过 12,000 字符，请拆分任务')
      return
    }
    if (!text.trim() || /[\uFFFD]/u.test(text) || text.includes(String.fromCharCode(0))) {
      toast.error('仅支持非空的 UTF-8 文本附件')
      return
    }
    setAttachments((prev) => [...prev, { filename: file.name, excerpt: text }])
  }

  const submitPrompt = async (text?: string) => {
    const clean = (text ?? prompt).trim()
    if (!clean || submitting) return
    const ok = await onSubmit({
      instruction: clean,
      environment: activeEnvName || 'test',
      client_targets: targets,
      attachments: attachments.map((a) => ({ filename: a.filename, excerpt: a.excerpt })),
    })
    if (ok !== false) {
      setPrompt('')
      setAttachments([])
    }
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void submitPrompt()
    }
  }

  return (
    <div className="flex h-full w-full flex-col items-center overflow-y-auto px-6 py-8">
      <div className="my-auto w-full max-w-2xl space-y-6">
        <div className="space-y-1.5 text-center">
          <h1 className="text-2xl font-semibold tracking-tight" style={{ color: 'var(--lg-text)' }}>
            今天要测试什么？
          </h1>
          <p className="lg-muted text-sm">
            写明测试对象、业务要求或预期值。可附上需求文本，先预览检查再执行。
          </p>
        </div>

        {(!activePackSlug || (activePack?.slug === 'demo-webapp' && activePack.db_bound === false)) &&
          <div className="glass-sub space-y-1 rounded-xl p-3 text-sm">
            <p>{activePackSlug ? '当前使用演示配置包，结果仅适用于演示环境。' : '此项目还没有可用配置包。'}</p>
            {onboard
              ? <button type="button" className="underline" onClick={() => openOnboarding('new')}>接入自己的测试环境和需求</button>
              : <p>请联系项目负责人接入业务环境，或切换到已配置的项目。</p>}
          </div>}

        <div className="glass-panel rounded-2xl p-3">
          {attachments.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-1.5 px-1">
              {attachments.map((a, idx) => (
                <span key={`${a.filename}-${idx}`} className="glass-sub inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs">
                  <span className="max-w-[160px] truncate">{a.filename}</span>
                  <button
                    type="button"
                    aria-label={`移除附件-${a.filename}`}
                    onClick={() => setAttachments((prev) => prev.filter((_, i) => i !== idx))}
                    className="opacity-70 hover:opacity-100"
                  >
                    <X className="size-3" aria-hidden="true" />
                  </button>
                </span>
              ))}
            </div>
          )}

          <textarea
            aria-label="输入自然语言测试目标"
            rows={3}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="例如：只读验证本版本核心主链路、权限隔离、安全响应头与移动端布局…"
            className="w-full resize-none bg-transparent px-1.5 py-1 text-sm focus:outline-none"
            style={{ color: 'var(--lg-text)' }}
          />

          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 pt-1">
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <input ref={fileRef} type="file" accept=".md,.txt,.yaml,.yml,.json" className="hidden" onChange={(e) => void handleAttachFile(e)} />
              <button
                type="button"
                title="支持 .md / .txt / .yaml / .json 文档"
                onClick={() => fileRef.current?.click()}
                className="glass-sub inline-flex items-center gap-1 rounded-full px-2.5 py-1 transition-opacity hover:opacity-90"
                style={{ color: 'var(--lg-muted)' }}
              >
                <Paperclip className="size-3.5" aria-hidden="true" />
                <span>附件</span>
              </button>
              <select
                aria-label="目标环境"
                value={envEntries.some(([k]) => k === activeEnvName) ? activeEnvName : envEntries[0]?.[0] || 'test'}
                onChange={(e) => setActiveEnvName(e.target.value)}
                className="glass-sub cursor-pointer rounded-full px-2.5 py-1 text-xs focus:outline-none"
                style={{ color: 'var(--lg-muted)' }}
              >
                {envEntries.length === 0 ? (
                  <>
                    <option value="test">test</option>
                    <option value="prod">prod · 生产只读</option>
                  </>
                ) : (
                  envEntries.map(([envKey, cfg]) => (
                    <option key={envKey} value={envKey}>
                      {envKey}{cfg.is_production ? ' · 生产只读' : ''}
                    </option>
                  ))
                )}
              </select>
              {[
                { id: 'desktop_chromium', label: 'PC' },
                { id: 'mobile_h5', label: 'H5' },
                ...readyDevices.slice(0, 2).map((d) => ({ id: d.device_id, label: d.model || d.platform })),
              ].map((t) => {
                const selected = targets.includes(t.id)
                return (
                  <button
                    key={t.id}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => toggleTarget(t.id)}
                    className="rounded-full px-2.5 py-1 text-xs transition-colors"
                    style={{
                      background: selected ? 'var(--lg-accent-soft)' : 'var(--lg-surface-subtle)',
                      color: selected ? 'var(--lg-accent)' : 'var(--lg-muted)',
                      border: `1px solid ${selected ? 'var(--lg-accent)' : 'var(--lg-border-outer)'}`,
                    }}
                  >
                    {t.label}
                  </button>
                )
              })}
            </div>

            <button
              type="button"
              aria-label="发送测试目标"
              disabled={!prompt.trim() || submitting}
              onClick={() => void submitPrompt()}
              className="glass-btn-primary flex size-8 shrink-0 items-center justify-center rounded-full disabled:opacity-40"
            >
              <ArrowUp className="size-4" aria-hidden="true" />
            </button>
          </div>
        </div>

        <BusinessPreview body={{ instruction: prompt, environment: activeEnvName || 'test', pack_slug: activePackSlug,
          version_id: activeVersionId || undefined, client_targets: targets, attachments }} />
        <div className="flex flex-wrap justify-center gap-2 text-xs">
          {STARTER_PROMPTS.map((chip) => (
            <button
              key={chip}
              type="button"
              onClick={() => void submitPrompt(chip)}
              disabled={submitting}
              className="glass-sub rounded-full px-3.5 py-1.5 transition-opacity hover:opacity-90 disabled:opacity-50"
              style={{ color: 'var(--lg-muted)' }}
            >
              {chip}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}
