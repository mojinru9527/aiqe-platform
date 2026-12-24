import { useQuery } from '@tanstack/react-query'
import { Copy, Download, FileCheck2 } from 'lucide-react'
import { toast } from 'sonner'
import { getVersionAcceptanceReport } from '../api'
import { GlassBadge, GlassButton, GlassModal } from '../primitives'

interface Props {
  open: boolean
  versionId: string
  versionCode: string
  onClose: () => void
}

export function AcceptanceReportModal({ open, versionId, versionCode, onClose }: Props) {
  const { data: report, isLoading, refetch } = useQuery({
    queryKey: ['liquid-acceptance-report', versionId],
    queryFn: () => getVersionAcceptanceReport(versionId),
    enabled: open && Boolean(versionId),
    retry: false,
  })

  const handleCopy = async () => {
    if (!report?.markdown) return
    try {
      await navigator.clipboard.writeText(report.markdown)
      toast.success('验收报告 Markdown 已复制到剪贴板')
    } catch {
      toast.error('复制失败，请使用下载按钮')
    }
  }

  const handleDownload = () => {
    if (!report?.markdown) return
    const blob = new Blob([report.markdown], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `acceptance-report-${versionCode || 'version'}.md`
    a.click()
    URL.revokeObjectURL(url)
    toast.success('验收交付报告已下载')
  }

  return (
    <GlassModal open={open} title={`版本验收交付报告 · ${versionCode}`} onClose={onClose}>
      <div className="space-y-3 text-xs">
        {isLoading ? (
          <div className="glass-sub rounded-2xl p-6 text-center lg-muted">正在汇总需求、评测基线、实跑证据与缺陷账本…</div>
        ) : !report ? (
          <div className="glass-sub rounded-2xl p-6 text-center lg-muted">暂无法生成验收报告，请稍后重试。</div>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <GlassBadge tone="accent">
                  <FileCheck2 className="size-3" aria-hidden="true" />
                  <span>结论：{report.version.status}</span>
                </GlassBadge>
                <GlassBadge tone="neutral">
                  摘要指纹：{report.report_digest.slice(0, 12)}
                </GlassBadge>
              </div>
              <div className="flex items-center gap-1.5">
                <GlassButton size="sm" onClick={() => void refetch()}>刷新报告</GlassButton>
                <GlassButton size="sm" onClick={() => void handleCopy()}>
                  <Copy className="size-3.5" aria-hidden="true" />
                  <span>复制 Markdown</span>
                </GlassButton>
                <GlassButton variant="primary" size="sm" onClick={handleDownload}>
                  <Download className="size-3.5" aria-hidden="true" />
                  <span>导出 .md 报告</span>
                </GlassButton>
              </div>
            </div>

            <pre
              className="max-h-96 overflow-auto whitespace-pre-wrap rounded-2xl p-3.5 font-mono text-xs leading-relaxed"
              style={{ background: 'var(--lg-code-bg)' }}
            >
              {report.markdown}
            </pre>
          </>
        )}
      </div>
    </GlassModal>
  )
}
