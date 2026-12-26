import { ShieldCheck, Sparkles } from 'lucide-react'
import type { AdversarialPlaybookItem } from '../api'

interface Props {
  playbooks: AdversarialPlaybookItem[]
  selectedIds: string[]
  onToggle: (id: string) => void
  onApplyRecommended?: () => void
}

export function PlaybookPickerBar({ playbooks, selectedIds, onToggle, onApplyRecommended }: Props) {
  const recommendedCount = playbooks.filter((p) => p.recommended || p.matched_score > 0).length
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2 font-medium lg-muted">
        <div className="flex items-center gap-1.5">
          <ShieldCheck className="size-3.5" aria-hidden="true" />
          <span>{playbooks.length || 8} 大资深测试对抗模式库（按需求自动推荐，勾选即注入评测集）：</span>
        </div>
        {onApplyRecommended && recommendedCount > 0 && (
          <button
            type="button"
            onClick={onApplyRecommended}
            className="inline-flex items-center gap-1 text-[11px] font-medium"
            style={{ color: 'var(--lg-accent)' }}
          >
            <Sparkles className="size-3" aria-hidden="true" />
            <span>一键采纳推荐 ({recommendedCount})</span>
          </button>
        )}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {playbooks.map(({ playbook, matched_score, matched_reasons, recommended }) => {
          const checked = selectedIds.includes(playbook.playbook_id)
          const isMatched = matched_score > 0 || recommended
          const title = matched_reasons?.length ? `推荐理由：${matched_reasons.join('、')}` : playbook.description
          return (
            <button
              key={playbook.playbook_id}
              type="button"
              title={title}
              onClick={() => onToggle(playbook.playbook_id)}
              className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium transition-colors"
              style={{
                background: checked ? 'var(--lg-accent-soft)' : 'var(--lg-surface-subtle)',
                color: checked ? 'var(--lg-accent)' : 'var(--lg-muted)',
                border: '1px solid var(--lg-border-outer)',
              }}
            >
              <span>{playbook.title.split('（')[0]}</span>
              {isMatched && <span className="text-[10px] opacity-80">推荐</span>}
            </button>
          )
        })}
      </div>
    </div>
  )
}
