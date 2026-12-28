import type { Binding } from '../apiBusiness'
import { buildArtifactUrl, type UnifiedRunSnapshot, type UnifiedRunStepRecord } from '../apiRuns'
import { GlassBadge } from '../primitives'
import { ArtifactImage } from './ArtifactImage'

const titles = { h5: 'H5', web: '网页', admin: '管理后台', api: '接口' }

export function BusinessFrames({ snapshot, step }: { snapshot: UnifiedRunSnapshot; step: UnifiedRunStepRecord }) {
  const context = snapshot.session.planning_provenance as { business_binding?: Binding } | undefined
  const images = snapshot.artifacts.filter(a => a.kind === 'screenshot' && a.mime_type === 'image/png')
  return <section aria-label="跨端页面证据" className="mx-auto max-w-3xl space-y-3">
    <p className="text-sm font-medium">{String(step.observation?.reason || step.status)}</p>
    {images.map(image => {
      const source = context?.business_binding?.sources.find(s => s.name === image.step_id)
      const title = (source?.channel && titles[source.channel]) || image.name || '页面'
      const results = step.assertions?.filter(a => a.source && a.source === image.step_id) || []
      return <figure key={image.id} className="glass-sub space-y-2 rounded-2xl p-3">
        <figcaption className="flex flex-wrap items-center gap-2 text-xs">
          <strong>{title}</strong>
          <span className="lg-muted break-all">{source?.path}</span>
          {results.map((a, i) => (
            <GlassBadge key={i} tone={a.passed ? 'success' : a.status === 'BLOCKED' ? 'warning' : 'danger'}>
              {a.label} · {a.passed ? '通过' : a.status === 'BLOCKED' ? '缺证' : '失败'}
            </GlassBadge>
          ))}
        </figcaption>
        <ArtifactImage src={buildArtifactUrl(snapshot.run_id, image.id)} alt={title + ' 页面证据'}
          className="mx-auto block max-h-[52vh] w-full rounded-xl object-contain" />
        {image.sha256 && <details className="lg-muted break-all font-mono text-xs">
          <summary className="cursor-pointer">SHA-256 · {image.sha256.slice(0, 12)}…</summary>
          {image.sha256}
        </details>}
      </figure>
    })}
  </section>
}
