import { GlassModal } from '../primitives'
import type { KnowledgeDocPreview } from '../apiKnowledge'

interface Props {
  doc: KnowledgeDocPreview | null
  loading: boolean
  onClose: () => void
}

export function KnowledgeDocPreviewModal({ doc, loading, onClose }: Props) {
  return (
    <GlassModal open={Boolean(doc) || loading} title={doc?.title || '加载知识文档…'} onClose={onClose}>
      {doc && (
        <div className="lg-muted mb-2 font-mono text-xs">
          {doc.path} · {doc.char_count} 字符{doc.truncated ? '（已截断预览）' : ''}
        </div>
      )}
      {loading && !doc ? (
        <div className="glass-sub h-48 animate-pulse rounded-2xl opacity-60" />
      ) : (
        <pre
          className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-words rounded-2xl p-4 font-mono text-xs leading-relaxed"
          style={{ background: 'var(--lg-code-bg)' }}
        >
          {doc?.content || '文档内容为空'}
        </pre>
      )}
    </GlassModal>
  )
}
