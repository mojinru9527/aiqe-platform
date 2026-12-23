import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/ui'
import { Database, Globe, RefreshCw, Sparkles } from '@/lib/icons'
import {
  discoverPageToKnowledge,
  fetchBusinessKnowledgeCards,
  importXmindDirectoryToKnowledge,
  uploadKnowledgeXmind,
  syncLanhuToKnowledge,
  syncPackToKnowledge,
  upsertBusinessKnowledgeCard,
  type BusinessKnowledgeList,
} from '@/api/knowledge'

const CARD_TYPE_LABELS: Record<string, string> = {
  domain_glossary: '业务术语',
  page_spec: '页面规范',
  user_journey: '核心链路',
  business_rule: '业务规则',
  xmind_case: 'XMind 用例',
  pack_doc: 'Pack 文档',
  api_catalog: '接口目录',
  learned_fact: '实测沉淀',
}

export default function BusinessKbPanel({ canMaintain }: { canMaintain: boolean }) {
  const [data, setData] = useState<BusinessKnowledgeList | null>(null)
  const [filterType, setFilterType] = useState<string>('')
  const [loading, setLoading] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [syncingLanhu, setSyncingLanhu] = useState(false)
  const [importing, setImporting] = useState(false)
  const [discovering, setDiscovering] = useState(false)
  const [xmindDir, setXmindDir] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [uploadKey, setUploadKey] = useState(0)
  const [discoverUrl, setDiscoverUrl] = useState('https://app.example.test/')
  const [discoverClient, setDiscoverClient] = useState<'desktop_chromium' | 'android_real_chrome'>('desktop_chromium')

  const [cardType, setCardType] = useState<'domain_glossary' | 'page_spec' | 'user_journey' | 'business_rule'>('domain_glossary')
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [saving, setSaving] = useState(false)

  const loadCards = useCallback(async (typeFilter = filterType) => {
    setLoading(true)
    try {
      const res = await fetchBusinessKnowledgeCards(typeFilter || undefined)
      setData(res)
    } catch {
      // ignore initial error if permissions restrict
    } finally {
      setLoading(false)
    }
  }, [filterType])

  useEffect(() => {
    void loadCards(filterType)
  }, [filterType, loadCards])

  const handleSyncPack = async () => {
    setSyncing(true)
    try {
      const res = await syncPackToKnowledge('demo-webapp')
      toast.success(`已同步 ${res.synced_sources} 份 Pack 知识（${res.total_chunks} 个切片 / ${res.api_services} 个微服务）`)
      await loadCards()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '同步 Pack 知识失败')
    } finally {
      setSyncing(false)
    }
  }

  const handleSyncLanhu = async () => {
    setSyncingLanhu(true)
    try {
      const res = await syncLanhuToKnowledge()
      toast.success(`扫描蓝湖 ${res.scanned_pages} 页，新同步 ${res.synced_sources} 份页面规格（${res.total_chunks} 切片）`)
      await loadCards()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '同步蓝湖页面规格失败')
    } finally {
      setSyncingLanhu(false)
    }
  }

  const uploadXmind = async () => {
    if (!file || importing) return
    if (!file.name.toLowerCase().endsWith('.xmind') || file.size > 10 * 1024 * 1024 || !file.size) {
      toast.error('请选择不超过 10 MB 的非空 .xmind 文件')
      return
    }
    setImporting(true)
    try {
      const result = await uploadKnowledgeXmind(file)
      if (result.deduplicated) toast.info('相同内容已在知识库中，已跳过')
      else toast.success(`已导入 ${result.path_count} 条测试路径，生成 ${result.total_chunks} 个切片`)
      setFile(null)
      setUploadKey((n) => n + 1)
      await loadCards()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'XMind 上传失败')
    } finally {
      setImporting(false)
    }
  }

  const handleImportXmind = async (dryRun: boolean) => {
    if (!xmindDir.trim()) return
    setImporting(true)
    try {
      const res = await importXmindDirectoryToKnowledge({
        directory_path: xmindDir.trim(),
        dry_run: dryRun,
      })
      if (dryRun) {
        toast.info(`预扫描命中 ${res.matched_count} 个 CamelTv XMind 文件（跳过 ${res.skipped_count} 个非本项目文件）`)
      } else {
        toast.success(`已导入 ${res.imported_sources} 个 XMind 知识源（共 ${res.total_chunks} 个切片）`)
        await loadCards()
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '导入 XMind 目录失败')
    } finally {
      setImporting(false)
    }
  }

  const handleDiscoverPage = async () => {
    if (!discoverUrl.trim()) return
    setDiscovering(true)
    try {
      const res = await discoverPageToKnowledge({
        url: discoverUrl.trim(),
        client_target: discoverClient,
      })
      toast.success(`已探测 ${res.final_url}（HTTP ${res.http_status}，提取 ${res.interactive_count} 个交互元素）并入库`)
      await loadCards()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '页面自动探测失败')
    } finally {
      setDiscovering(false)
    }
  }

  const handleSaveCard = async () => {
    if (!title.trim() || !content.trim()) {
      toast.error('请填写知识标题与内容')
      return
    }
    setSaving(true)
    try {
      await upsertBusinessKnowledgeCard({
        card_type: cardType,
        title: title.trim(),
        content: content.trim(),
      })
      toast.success('业务知识卡片已入库并向量化')
      setTitle('')
      setContent('')
      await loadCards()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存知识卡片失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="text-base flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-primary" />
              自然语言测试业务知识底座（KB vNext）
            </CardTitle>
            <CardDescription>
              汇聚业务术语、移动端/Web 页面规范、核心业务链路、蓝湖原型页、Pack 接口目录与筛选后的 XMind 用例知识
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant={data && data.readiness_score >= 80 ? 'default' : 'secondary'}>
              NL 测试就绪度 {data?.readiness_score ?? 0}%
            </Badge>
            <Button type="button" size="sm" variant="outline" onClick={() => void loadCards()} disabled={loading}>
              <RefreshCw className={`h-3.5 w-3.5 mr-1 ${loading ? 'animate-spin' : ''}`} />
              刷新
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap gap-1.5">
          <Badge
            variant={filterType === '' ? 'default' : 'outline'}
            className="text-xs cursor-pointer"
            onClick={() => setFilterType('')}
          >
            全部
          </Badge>
          {Object.entries(CARD_TYPE_LABELS).map(([k, label]) => (
            <Badge
              key={k}
              variant={filterType === k ? 'default' : 'outline'}
              className="text-xs cursor-pointer"
              onClick={() => setFilterType(filterType === k ? '' : k)}
            >
              {label}: {data?.counts?.[k] ?? 0}
            </Badge>
          ))}
        </div>

        {canMaintain && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 pt-1">
            <div className="rounded-md border p-3 space-y-2.5">
              <div className="text-xs font-semibold flex items-center gap-1.5">
                <Database className="h-3.5 w-3.5" />
                一键知识同步（Project Pack / 蓝湖 / 本地 XMind 筛选导入）
              </div>
              <div className="flex flex-wrap gap-2">
                <Button type="button" size="sm" onClick={() => void handleSyncPack()} disabled={syncing}>
                  {syncing ? '同步中...' : '同步默认 Project Pack'}
                </Button>
                <Button type="button" size="sm" variant="outline" onClick={() => void handleSyncLanhu()} disabled={syncingLanhu}>
                  {syncingLanhu ? '同步中...' : '同步蓝湖页面规格'}
                </Button>
              </div>
              <div className="space-y-1.5">
                <p className="text-xs text-muted-foreground">上传本机 XMind 文件（限 10 MB），按文件名和根主题筛选体育业务用例。</p>
                <div className="flex flex-wrap items-center gap-2">
                  <Input key={uploadKey} type="file" accept=".xmind" aria-label="选择 XMind 文件"
                    className="min-w-0 flex-1 text-xs" disabled={importing}
                    onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
                  <Button type="button" size="sm" onClick={() => void uploadXmind()} disabled={!file || importing}>
                    上传并导入
                  </Button>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  value={xmindDir}
                  onChange={(e) => setXmindDir(e.target.value)}
                  aria-label="服务器 XMind 目录路径" placeholder="或输入服务器 XMind 目录路径"
                  className="h-8 text-xs flex-1 min-w-[180px]"
                />
                <Button type="button" size="sm" variant="outline" onClick={() => void handleImportXmind(true)} disabled={importing || !xmindDir.trim()}>
                  预筛选
                </Button>
                <Button type="button" size="sm" variant="secondary" onClick={() => void handleImportXmind(false)} disabled={importing || !xmindDir.trim()}>
                  {importing ? '导入中...' : '筛选导入'}
                </Button>
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-1 border-t">
                <Globe className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
                <Input
                  value={discoverUrl}
                  onChange={(e) => setDiscoverUrl(e.target.value)}
                  placeholder="输入测试页 URL 自动探测页面规范..."
                  className="h-8 text-xs flex-1 min-w-[160px]"
                />
                <Select value={discoverClient} onValueChange={(v) => setDiscoverClient(v as typeof discoverClient)}>
                  <SelectTrigger className="w-[120px] h-8 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="desktop_chromium">桌面抓取</SelectItem>
                    <SelectItem value="android_real_chrome">安卓真机抓取</SelectItem>
                  </SelectContent>
                </Select>
                <Button type="button" size="sm" variant="outline" onClick={() => void handleDiscoverPage()} disabled={discovering}>
                  {discovering ? '探测中...' : '探测入库'}
                </Button>
              </div>
            </div>

            <div className="rounded-md border p-3 space-y-2">
              <div className="text-xs font-semibold">快速沉淀业务知识卡片</div>
              <div className="flex gap-2">
                <Select value={cardType} onValueChange={(v) => setCardType(v as typeof cardType)}>
                  <SelectTrigger className="w-[120px] h-8 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="domain_glossary">业务术语</SelectItem>
                    <SelectItem value="page_spec">页面规范</SelectItem>
                    <SelectItem value="user_journey">核心链路</SelectItem>
                    <SelectItem value="business_rule">业务规则</SelectItem>
                  </SelectContent>
                </Select>
                <Input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="标题（如：移动端首页底部导航规范）"
                  className="h-8 text-xs flex-1"
                />
              </div>
              <div className="flex gap-2">
                <Input
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                  placeholder="结构化描述路由、交互规则、接口口径或断言 Oracle..."
                  className="h-8 text-xs flex-1"
                />
                <Button type="button" size="sm" onClick={() => void handleSaveCard()} disabled={saving}>
                  {saving ? '入库中...' : '入库'}
                </Button>
              </div>
            </div>
          </div>
        )}

        {data && data.items.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2 max-h-72 overflow-y-auto pr-1">
            {data.items.slice(0, 20).map((item) => (
              <div key={item.id} className="rounded-md border p-2.5 text-xs space-y-1 bg-muted/10">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold truncate">{item.title}</span>
                  <Badge variant="secondary" className="text-[10px] shrink-0">
                    {CARD_TYPE_LABELS[item.card_type] || item.card_type}
                  </Badge>
                </div>
                <p className="text-muted-foreground line-clamp-2 whitespace-pre-wrap">{item.excerpt}</p>
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
