import { Compass, FileText } from 'lucide-react'
import type { OnboardingDiscoverResult } from '../api'
import { GlassButton } from '../primitives'

interface Props {
  useBrowser: boolean
  discovering: boolean
  discoverRes: OnboardingDiscoverResult | null
  openApiUrl: string
  prdText: string
  onUseBrowserChange: (v: boolean) => void
  onOpenApiUrlChange: (v: string) => void
  onPrdTextChange: (v: string) => void
  onDiscover: () => void
  onPrev: () => void
  onNext: () => void
}

export function OnboardingStep2Discovery({
  useBrowser,
  discovering,
  discoverRes,
  openApiUrl,
  prdText,
  onUseBrowserChange,
  onOpenApiUrlChange,
  onPrdTextChange,
  onDiscover,
  onPrev,
  onNext,
}: Props) {
  return (
    <div className="space-y-4">
      <div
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
      </div>

      {discoverRes && (
        <div
          className="glass-sub rounded-2xl p-3 font-medium"
          style={{ background: 'var(--lg-success-soft)', color: 'var(--lg-success)' }}
        >
          勘探完成（{discoverRes.discovery_mode || 'static_html'} · HTTP {discoverRes.http_status} · {discoverRes.latency_ms}ms）：
          发现 {discoverRes.discovered_routes.length} 个路由、{discoverRes.discovered_controls.length} 个控件、
          {discoverRes.discovered_xhr_endpoints.length} 个 XHR 接口。
        </div>
      )}

      <div className="glass-sub space-y-3 rounded-2xl p-4">
        <div className="flex items-center gap-1.5 font-bold">
          <FileText className="size-4" style={{ color: 'var(--lg-accent)' }} aria-hidden="true" />
          <span>可选补充导入：PRD 需求要点 / OpenAPI 契约地址</span>
        </div>
        <label className="block space-y-1">
          <span className="font-medium lg-muted">OpenAPI / Swagger 文档 URL（可选）</span>
          <input
            aria-label="OpenAPI 文档地址"
            placeholder="https://api-staging.example.org/openapi.json"
            value={openApiUrl}
            onChange={(e) => onOpenApiUrlChange(e.target.value)}
            className="glass-pill w-full rounded-xl px-3 py-1.5 font-mono text-xs focus:outline-none"
          />
        </label>
        <label className="block space-y-1">
          <span className="font-medium lg-muted">PRD 核心业务规则摘要（每行一条，下一步将自动汇入 AI 认知校对）</span>
          <textarea
            aria-label="PRD 需求要点导入"
            rows={3}
            placeholder="例如：配置保存接口必须校验 ETag 乐观锁；多账号切换后禁止草稿串号"
            value={prdText}
            onChange={(e) => onPrdTextChange(e.target.value)}
            className="glass-pill w-full rounded-xl px-3 py-2 text-xs focus:outline-none"
          />
        </label>
      </div>

      <div className="flex items-center justify-between">
        <GlassButton onClick={onPrev}>上一步</GlassButton>
        <GlassButton variant="primary" onClick={onNext}>下一步：AI 认知校对与一键体检</GlassButton>
      </div>
    </div>
  )
}
