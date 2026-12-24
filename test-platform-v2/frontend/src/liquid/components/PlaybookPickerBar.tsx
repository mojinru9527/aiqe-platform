import { ShieldCheck } from 'lucide-react'
import type { AdversarialPlaybookItem } from '../api'

interface Props {
  playbooks: AdversarialPlaybookItem[]
  selectedIds: string[]
  onToggle: (id: string) => void
}

export function PlaybookPickerBar({ playbooks, selectedIds, onToggle }: Props) {
  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-1.5 font-medium lg-muted">
        <ShieldCheck className="size-3.5" aria-hidden="true" />
        <span>7 大资深测试对抗模式库（勾选即自动注入评测集）：</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {playbooks.map(({ playbook }) => {
          const checked = selectedIds.includes(playbook.playbook_id)
          return (
            <button
              key={playbook.playbook_id}
              type="button"
              onClick={() => onToggle(playbook.playbook_id)}
              className="rounded-full px-2.5 py-1 text-xs font-medium transition-colors"
              style={{
                background: checked ? 'var(--lg-accent-soft)' : 'var(--lg-surface-subtle)',
                color: checked ? 'var(--lg-accent)' : 'var(--lg-muted)',
                border: '1px solid var(--lg-border-outer)',
              }}
            >
              {playbook.title.split('（')[0]}
            </button>
          )
        })}
      </div>
    </div>
  )
}
