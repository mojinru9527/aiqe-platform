import { useState } from 'react'
import { Camera } from 'lucide-react'
import type { RunTraceStepItem } from '../api'
import { GlassModal } from '../primitives'

interface Props {
  steps: RunTraceStepItem[]
  onSelectStep: (step: RunTraceStepItem) => void
}

export function ScreenshotFilmstrip({ steps, onSelectStep }: Props) {
  const [preview, setPreview] = useState<RunTraceStepItem | null>(null)
  if (steps.length === 0) return null

  return (
    <>
      <div className="glass-sub space-y-1.5 rounded-2xl p-3">
        <div className="flex items-center gap-1.5 font-semibold">
          <Camera className="size-3.5" aria-hidden="true" />
          <span>截屏回放 Filmstrip（{steps.length} 帧）</span>
        </div>
        <div className="flex gap-2 overflow-x-auto pb-1">
          {steps.map((st) => (
            <button
              key={st.id}
              type="button"
              onClick={() => {
                onSelectStep(st)
                setPreview(st)
              }}
              className="glass-pill shrink-0 space-y-1 rounded-xl p-2 text-left"
            >
              <img
                src={st.screenshot_path}
                alt={`步骤 ${st.step_id} 截屏缩略图`}
                className="h-14 w-24 rounded-lg object-cover"
                loading="lazy"
              />
              <div className="font-mono font-semibold">{st.step_id}</div>
            </button>
          ))}
        </div>
      </div>

      <GlassModal
        open={Boolean(preview)}
        title={`截屏回放预览 · ${preview?.step_id || ''}`}
        onClose={() => setPreview(null)}
      >
        {preview && (
          <div className="space-y-2 text-xs">
            <img
              src={preview.screenshot_path}
              alt={`步骤 ${preview.step_id} 截屏大图`}
              className="max-h-[60vh] w-full rounded-xl object-contain"
            />
            <div className="lg-muted font-mono">{preview.screenshot_path}</div>
          </div>
        )}
      </GlassModal>
    </>
  )
}
