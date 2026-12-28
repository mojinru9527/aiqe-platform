import { type ChangeEvent, useState } from 'react'
import { Compass, FileText, Upload } from 'lucide-react'
import { toast } from 'sonner'
import { importOnboardingDoc, type ImportedDocResult, type OnboardingDiscoverResult } from '../api'
import { GlassBadge, GlassButton } from '../primitives'

interface Props {
  allowPrivate: boolean
  hasWeb: boolean
  importedDoc: ImportedDocResult | null
  uploadedName: string
  onUploadName: (name: string) => void
  useBrowser: boolean
  discovering: boolean
  discoverRes: OnboardingDiscoverResult | null
  openApiUrl: string
  prdText: string
  onUseBrowserChange: (v: boolean) => void
  onOpenApiUrlChange: (v: string) => void
  onPrdTextChange: (v: string) => void
  onDocImported: (doc: ImportedDocResult) => void
  onDiscover: () => void
  onPrev: () => void
  onNext: () => void
}

export function OnboardingStep2Discovery({
  hasWeb, allowPrivate, importedDoc, uploadedName, onUploadName,
  useBrowser,
  discovering,
  discoverRes,
  openApiUrl,
  prdText,
  onUseBrowserChange,
  onOpenApiUrlChange,
  onPrdTextChange,
  onDocImported,
  onDiscover,
  onPrev,
  onNext,
}: Props) {
  const [parsing, setParsing] = useState(false)
  const parse = async (content: string, filename: string, advance = false) => {
    if (!content.trim() && !openApiUrl.trim()) {
      if (advance) onNext()
      return
    }
    if (content.length > 500000) {
      toast.error('正文超过 50 万字符，请拆分后再导入')
      return
    }
    setParsing(true)
    try {
      const doc = await importOnboardingDoc({
        content, filename: filename || 'inline-prd.md',
        openapi_url: openApiUrl.trim() || undefined, allow_private: allowPrivate,
      })
      onDocImported(doc)
      if (advance) onNext()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '解析失败，请检查资料后重试')
    } finally { setParsing(false) }
  }

  const handleFileUpload = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    e.target.value = ''
    if (file.size > 2000000) { toast.error('文件过大，请按 50 万字符以内拆分后导入'); return }
    const text = await file.text()
    onUploadName(file.name)
    onPrdTextChange(text)
    await parse(text, file.name)
  }

  return (
    <div className="space-y-4">
      {hasWeb ? <div
        className="glass-sub flex flex-wrap items-center justify-between gap-3 rounded-2xl p-4"
        style={{ borderColor: 'var(--lg-accent)' }}
      >
        <div className="max-w-xl space-y-1">
          <div className="flex items-center gap-1.5 text-sm font-bold" style={{ color: 'var(--lg-accent)' }}>
            <Compass className="size-4" aria-hidden="true" />
            <span>零文档自动勘探测试环境（Site Discovery）</span>
          </div>
          <p className="lg-muted">自动探测核心路由、交互控件选择器与 XHR 接口清单，无需手动整理文档。</p>
          <label className="inline-flex cursor-pointer items-center gap-1.5 font-medium">
            <input type="checkbox" checked={useBrowser} onChange={(e) => onUseBrowserChange(e.target.checked)} />
            <span>启用无头浏览器深度渲染 SPA 路由与实时 XHR</span>
          </label>
        </div>
        <GlassButton variant="primary" onClick={onDiscover} disabled={discovering}>
          <Compass className="size-3.5" aria-hidden="true" />
          <span>{discovering ? '勘探中…' : '一键自动勘探环境'}</span>
        </GlassButton>
      </div> : <p className="lg-muted">未填写 Web 入口，已跳过页面勘探。可以直接导入接口契约和需求。</p>}

      {discoverRes && (
        <div className="glass-sub space-y-2 rounded-2xl p-3">
          <div className="font-medium" style={{ color: 'var(--lg-success)' }}>
            勘探完成（{discoverRes.discovery_mode || 'static_html'} · HTTP {discoverRes.http_status} · {discoverRes.latency_ms}ms）：
            发现 {discoverRes.discovered_routes.length} 个路由、{discoverRes.discovered_controls.length} 个控件、
            {discoverRes.discovered_xhr_endpoints.length} 个 XHR 接口。
          </div>
          {discoverRes.discovered_routes.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {discoverRes.discovered_routes.slice(0, 8).map((rt, idx) => (
                <GlassBadge key={idx} tone="neutral" className="max-w-[200px] truncate font-mono">
                  {String((rt as { path?: string; href?: string }).path || (rt as { href?: string }).href || rt)}
                </GlassBadge>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="glass-sub space-y-3 rounded-2xl p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 font-bold">
            <FileText className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
            <span>上传 / 导入 PRD 文档或 OpenAPI 契约（自动识别资金安全红线）</span>
          </div>
          <div className="flex items-center gap-2">
            <label className="glass-pill inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1 font-medium">
              <Upload className="size-3.5" aria-hidden="true" />
              <span>上传 .md / .yaml / .json</span>
              <input
                aria-label="上传需求或接口文档"
                type="file" disabled={parsing}
                accept=".md,.txt,.yaml,.yml,.json"
                onChange={(e) => void handleFileUpload(e)}
                className="hidden"
              />
            </label>
            <GlassButton size="sm" disabled={parsing || (!prdText.trim() && !openApiUrl.trim())} onClick={() => void parse(prdText, uploadedName)}>
              <span>{parsing ? '解析中…' : '解析文档 / OpenAPI'}</span>
            </GlassButton>
          </div>
        </div>

        <label className="block space-y-1">
          <span className="font-medium lg-muted">OpenAPI / Swagger 文档 URL（可选）</span>
          <input
            aria-label="OpenAPI 文档地址"
            placeholder="https://api-staging.example.org/openapi.json"
            value={openApiUrl} disabled={parsing}
            onChange={(e) => onOpenApiUrlChange(e.target.value)}
            className="glass-pill w-full rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none"
          />
        </label>
        <label className="block space-y-1">
          <span className="font-medium lg-muted">PRD 核心业务规则 / 需求文档正文（支持直接粘贴或上方文件上传）</span>
          <textarea
            aria-label="PRD 需求要点导入"
            rows={4}
            placeholder="例如：1. 支付订阅接口 /pay/subscribe 禁止自动化真实扣费；2. 会员高清线路（开发中）"
            value={prdText}
            disabled={parsing} onChange={(e) => { onUploadName(''); onPrdTextChange(e.target.value) }}
            className="glass-pill w-full rounded-xl px-3 py-2 text-xs focus:outline-none"
          />
        </label>

        {importedDoc && (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <GlassBadge tone="success">已解析 {importedDoc.filename}</GlassBadge>
            <GlassBadge tone="accent">业务规则 {importedDoc.rules.length} 条</GlassBadge>
            <GlassBadge tone="neutral">接口端点 {importedDoc.endpoints.length} 个</GlassBadge>
            {importedDoc.redline_count > 0 && (
              <GlassBadge tone="danger">自动识别红线 {importedDoc.redline_count} 条</GlassBadge>
            )}
          </div>
        )}
      </div>

      <div className="flex items-center justify-between">
        <GlassButton onClick={onPrev}>上一步</GlassButton>
        <GlassButton variant="primary" disabled={parsing || discovering} onClick={() => importedDoc ? onNext() : void parse(prdText, uploadedName, true)}>下一步：AI 认知校对与一键体检</GlassButton>
      </div>
    </div>
  )
}
