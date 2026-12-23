import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle, Input } from '@/ui'
import { Plus, ShieldCheck, Trash2 } from '@/lib/icons'
import {
  deleteQaBusinessRule,
  fetchQaKnowledgeOverview,
  fetchQaPackDetail,
  fetchQaPacks,
  upsertQaBusinessRule,
  type QaKnowledgeOverview,
  type QaPackDetail,
} from '@/api/qaAgent'
import client from '@/api/client'

interface NoiseRuleItem {
  id: number | string
  rule_type?: string
  pattern?: string
  reason?: string
  status?: string
}

/** 业务知识库顶部的 AI Agent 规则面板：支持直接增删业务 Oracle 与噪音/误报规则。 */
export default function AgentOraclePanel() {
  const [pack, setPack] = useState<QaPackDetail | null>(null)
  const [overview, setOverview] = useState<QaKnowledgeOverview | null>(null)
  const [noiseRules, setNoiseRules] = useState<NoiseRuleItem[]>([])
  const [newRuleTitle, setNewRuleTitle] = useState('')
  const [newRuleDetail, setNewRuleDetail] = useState('')
  const [newNoisePattern, setNewNoisePattern] = useState('')
  const [newNoiseReason, setNewNoiseReason] = useState('')
  const [saving, setSaving] = useState(false)

  const loadAll = async () => {
    try {
      const packs = await fetchQaPacks()
      const target = packs.find((p) => p.slug === 'demo-webapp') ?? packs[0]
      if (target) {
        const [detail, ov] = await Promise.all([
          fetchQaPackDetail(target.slug),
          fetchQaKnowledgeOverview(target.slug).catch(() => null),
        ])
        setPack(detail)
        setOverview(ov)
      }
    } catch {
      // ignore if packs unavailable
    }
    try {
      const res = await client.get('/aiqe/admin/noise-rules', { suppressErrorToast: true } as Record<string, unknown>)
      const items = Array.isArray(res) ? res : ((res as { items?: NoiseRuleItem[] })?.items ?? [])
      setNoiseRules(items.slice(0, 20))
    } catch {
      // ignore
    }
  }

  useEffect(() => {
    void loadAll()
  }, [])

  const handleAddOracle = async () => {
    if (!pack || !newRuleTitle.trim() || !newRuleDetail.trim()) {
      toast.error('请填写规则标题与详细业务预期')
      return
    }
    setSaving(true)
    try {
      const updated = await upsertQaBusinessRule(pack.slug, {
        title: newRuleTitle.trim(),
        detail: newRuleDetail.trim(),
      })
      setPack((prev) => (prev ? { ...prev, sources: { ...prev.sources, business_rules: updated } } : prev))
      setNewRuleTitle('')
      setNewRuleDetail('')
      toast.success('已保存业务 Oracle 规则并注入 AI Agent 上下文')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '新增规则失败')
    } finally {
      setSaving(false)
    }
  }

  const handleDeleteOracle = async (ruleId: string) => {
    if (!pack) return
    try {
      const updated = await deleteQaBusinessRule(pack.slug, ruleId)
      setPack((prev) => (prev ? { ...prev, sources: { ...prev.sources, business_rules: updated } } : prev))
      toast.success('已删除业务 Oracle 规则')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '删除失败')
    }
  }

  const handleAddNoise = async () => {
    if (!newNoisePattern.trim() || !newNoiseReason.trim()) {
      toast.error('请填写匹配模式与已知误报说明')
      return
    }
    setSaving(true)
    try {
      await client.post('/aiqe/admin/noise-rules', {
        pattern: newNoisePattern.trim(),
        reason: newNoiseReason.trim(),
        action: 'suppress',
        scope: 'suite',
      })
      setNewNoisePattern('')
      setNewNoiseReason('')
      await loadAll()
      toast.success('已新增噪音/误报抑制规则')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '新增噪音规则失败')
    } finally {
      setSaving(false)
    }
  }

  const handleDeleteNoise = async (ruleId: number | string) => {
    try {
      await client.delete(`/aiqe/admin/noise-rules/${ruleId}`)
      setNoiseRules((prev) => prev.filter((r) => r.id !== ruleId))
      toast.success('已移除噪音规则')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '移除噪音规则失败')
    }
  }

  const rules = pack?.sources.business_rules ?? []

  return (
    <Card className="border-primary/20 bg-muted/20">
      <CardHeader className="pb-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-sm">
            <ShieldCheck className="size-4 text-primary" />
            AI Agent 业务规则（Oracle）与噪音/误报知识（可在线维护）
          </CardTitle>
          {pack && <Badge variant="secondary">{pack.display_name}</Badge>}
        </div>
        <CardDescription className="text-xs">
          以下业务预期与已知误报规则会自动注入到 AI 用例编译、自主探索与多模态诊断上下文中，防止 AI 不懂业务乱报错。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 text-xs">
        {overview && (
          <div className="rounded-lg border bg-background p-3 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-foreground">
                Agent 领域知识图谱与 OpenAPI 接口目录（共 {overview.api_catalog_total} 个接口）
              </span>
              <div className="flex flex-wrap gap-1.5">
                {Object.entries(overview.api_services).map(([svc, cnt]) => (
                  <Badge key={svc} variant="outline" className="text-[11px] font-normal">
                    {svc}: {cnt}
                  </Badge>
                ))}
              </div>
            </div>
            {overview.knowledge_files.length > 0 && (
              <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                {overview.knowledge_files.map((kf) => (
                  <details key={kf.name} className="rounded border bg-muted/20 p-2">
                    <summary className="cursor-pointer font-medium text-foreground">
                      {kf.name}（{kf.size_chars} 字符 · {kf.name.includes('learned') ? 'Agent 持续学习记忆' : '项目领域本体'}）
                    </summary>
                    <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words font-sans text-[11px] leading-relaxed text-muted-foreground">
                      {kf.preview}
                    </pre>
                  </details>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <div className="space-y-2">
          <p className="font-semibold text-foreground">业务 Oracle 规则（{rules.length}）</p>
          {pack && (
            <div className="flex flex-col gap-1.5 rounded border bg-background p-2">
              <Input className="h-7 text-xs" value={newRuleTitle} onChange={(e) => setNewRuleTitle(e.target.value)} placeholder="规则标题（如：非赛季空列表属正常）" />
              <div className="flex gap-1.5">
                <Input className="h-7 flex-1 text-xs" value={newRuleDetail} onChange={(e) => setNewRuleDetail(e.target.value)} placeholder="详细业务预期说明…" />
                <Button size="sm" className="h-7 px-2 text-xs" disabled={saving || !newRuleTitle.trim() || !newRuleDetail.trim()} onClick={() => void handleAddOracle()}>
                  <Plus className="mr-1 size-3" />
                  新增
                </Button>
              </div>
            </div>
          )}
          <ul className="space-y-1.5 max-h-60 overflow-auto">
            {rules.map((r) => (
              <li key={r.id} className="flex items-start justify-between gap-2 rounded border bg-background/80 p-2">
                <div>
                  <span className="font-medium text-foreground">{r.title}</span>
                  <p className="mt-0.5 text-muted-foreground">{r.detail}</p>
                </div>
                <Button size="sm" variant="ghost" className="h-6 w-6 p-0 shrink-0" onClick={() => void handleDeleteOracle(r.id)} aria-label={`删除规则 ${r.title}`}>
                  <Trash2 className="size-3 text-muted-foreground" />
                </Button>
              </li>
            ))}
            {rules.length === 0 && <li className="text-muted-foreground">暂无项目包业务规则</li>}
          </ul>
        </div>

        <div className="space-y-2">
          <p className="font-semibold text-foreground">已收拢的噪音/误报规则（{noiseRules.length}）</p>
          <div className="flex flex-col gap-1.5 rounded border bg-background p-2">
            <Input className="h-7 text-xs" value={newNoisePattern} onChange={(e) => setNewNoisePattern(e.target.value)} placeholder="匹配特征（如：demo-webapp:smoke-core:S02）" />
            <div className="flex gap-1.5">
              <Input className="h-7 flex-1 text-xs" value={newNoiseReason} onChange={(e) => setNewNoiseReason(e.target.value)} placeholder="误报/已知例外原因…" />
              <Button size="sm" className="h-7 px-2 text-xs" disabled={saving || !newNoisePattern.trim() || !newNoiseReason.trim()} onClick={() => void handleAddNoise()}>
                <Plus className="mr-1 size-3" />
                新增
              </Button>
            </div>
          </div>
          <ul className="space-y-1.5 max-h-60 overflow-auto">
            {noiseRules.map((nr) => (
              <li key={nr.id} className="flex items-start justify-between gap-2 rounded border bg-background/80 p-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[11px] truncate">{nr.pattern || nr.rule_type || nr.id}</span>
                    {nr.status && <Badge variant="outline" className="text-[10px]">{nr.status}</Badge>}
                  </div>
                  {nr.reason && <p className="mt-0.5 text-muted-foreground">{nr.reason}</p>}
                </div>
                <Button size="sm" variant="ghost" className="h-6 w-6 p-0 shrink-0" onClick={() => void handleDeleteNoise(nr.id)} aria-label="删除噪音规则">
                  <Trash2 className="size-3 text-muted-foreground" />
                </Button>
              </li>
            ))}
            {noiseRules.length === 0 && <li className="text-muted-foreground">当前无生效噪音规则（在报告页点击「标为已知问题」也可自动沉淀至此）。</li>}
          </ul>
        </div>
        </div>
      </CardContent>
    </Card>
  )
}
