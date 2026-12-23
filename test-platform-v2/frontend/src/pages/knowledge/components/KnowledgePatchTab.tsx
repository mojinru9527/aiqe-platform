import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Badge, Button, Card, CardContent, CardHeader, CardTitle } from '@/ui'
import { applyKnowledgePatch, listKnowledgePatches, type KnowledgePatchRecord } from '@/api/evalSets'

const filters = { pending: '待审核', applied: '已应用', rejected: '已拒绝' }
const actions: Record<string, string> = { add: '新增', update: '更新', supersede: '替换', deprecate: '废止' }

export default function KnowledgePatchTab({ canManage }: { canManage: boolean }) {
  const [status, setStatus] = useState('pending')
  const [rows, setRows] = useState<KnowledgePatchRecord[]>([])
  const [cursors, setCursors] = useState<number[]>([])
  const [revision, setRevision] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState<number | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    listKnowledgePatches(status, controller.signal, cursors[cursors.length - 1]).then((data) => {
      if (!controller.signal.aborted) setRows(data)
    }).catch((err) => {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '加载草案失败')
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [revision, status, cursors])

  const review = async (id: number, decision: 'apply' | 'reject') => {
    if (saving !== null) return
    setSaving(id)
    try {
      const result = await applyKnowledgePatch(id, decision)
      toast.success(result.retest_eval_set_id
        ? '新口径已应用，请到评测工作台审核复测草稿 #' + result.retest_eval_set_id
        : decision === 'apply' ? '知识变更已应用' : '已拒绝草案')
      setRevision((n) => n + 1)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '审核失败，请刷新后重试')
    } finally {
      setSaving(null)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">知识变更审核</CardTitle>
        <p className="text-xs text-muted-foreground">汇总当前项目所有评测集的变更。应用后将直接更新知识库。</p>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap gap-2">
          {Object.entries(filters).map(([key, label]) => (
            <Button key={key} type="button" size="sm" variant={status === key ? 'default' : 'outline'}
              aria-pressed={status === key} disabled={saving !== null} onClick={() => { setCursors([]); setStatus(key) }}>
              {label}
            </Button>
          ))}
          <Button type="button" size="sm" variant="ghost" disabled={loading || saving !== null}
            onClick={() => { setCursors([]); setRevision((n) => n + 1) }}>刷新</Button>
        </div>
        {loading ? <p role="status">正在加载草案…</p> : error ? <p role="alert">{error}</p> : (
          <>
            {!rows.length && <p className="text-sm text-muted-foreground">当前没有符合条件的变更</p>}
            {rows.slice(0, 50).map((row) => (
              <details key={row.id} className="rounded-md border p-3 text-sm">
                <summary className="cursor-pointer break-words">
                  <Badge variant="outline">{actions[row.operation] || row.operation}</Badge>
                  <span className="mx-2 font-medium">{row.proposed_title || `草案 #${row.id}`}</span>
                  <span className="text-xs text-muted-foreground">
                    {row.target_version || '未指定版本'} · {row.eval_set_id ? `评测集 #${row.eval_set_id}` : '项目级'}
                  </span>
                </summary>
                <div className="mt-3 space-y-2 break-words">
                  <p className="text-xs text-muted-foreground">
                    来源：{row.trigger_source} · 类型：{row.card_type}
                    {row.target_source_id && ` · 目标知识源 #${row.target_source_id}`}
                  </p>
                  <p>变更原因：{row.reason || '未填写'}</p>
                  {row.proposed_content && <p className="whitespace-pre-wrap rounded bg-muted p-2">{row.proposed_content}</p>}
                  {canManage && row.status === 'pending' && (
                    <div className="flex gap-2">
                      <Button type="button" size="sm" disabled={saving !== null}
                        onClick={() => void review(row.id, 'apply')}>应用变更</Button>
                      <Button type="button" size="sm" variant="outline" disabled={saving !== null}
                        onClick={() => void review(row.id, 'reject')}>拒绝草案</Button>
                    </div>
                  )}
                </div>
              </details>
            ))}
            {(rows.length > 50 || cursors.length > 0) && (
              <div className="flex items-center gap-2">
                <Button size="sm" type="button" variant="outline" disabled={!cursors.length || saving !== null}
                  onClick={() => setCursors(cursors.slice(0, -1))}>上一页</Button>
                <span className="text-xs">第 {cursors.length + 1} 页</span>
                <Button size="sm" type="button" variant="outline" disabled={rows.length <= 50 || saving !== null}
                  onClick={() => setCursors([...cursors, rows[49].id])}>下一页</Button>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  )
}
