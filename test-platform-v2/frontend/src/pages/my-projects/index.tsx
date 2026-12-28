import { useCallback, useState } from 'react'
import { useNavigate } from 'react-router'
import { useForm } from 'react-hook-form'
import { zodFormResolver } from '@/utils/zodFormResolver'
import { z } from 'zod'
import { toast } from 'sonner'
import { queryClient } from '@/lib/queryClient'
import api, { clearApiCache } from '@/api/client'
import { createProjectInvite } from '@/api/projectInvites'
import { fetchRoles, fetchUsers } from '@/api/system'
import { useLiquidStore } from '@/liquid/store'
import { useAuthStore } from '@/stores/auth'
import { Button } from '@/ui'
import { Input } from '@/ui'
import { Textarea } from '@/ui'
import { Badge } from '@/ui'
import DataTable, { type DataTableColumn } from '@/components/DataTable'
import { AsyncState } from '@/components/state'
import useApi from '@/hooks/useApi'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/ui'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/ui'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/ui'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/ui'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/ui'
import { cn } from '@/lib/utils'
import { GlassButton, GlassPanel } from '@/liquid/primitives'
import { Plus, Loader2, Users, Edit, Trash2, ArrowRight, RotateCcw, Link2, Copy } from '@/lib/icons'
import type { Project } from '@/types'

const projectSchema = z.object({
  code: z.string().min(1, '项目编码必填'),
  name: z.string().min(1, '项目名称必填'),
  description: z.string().optional(),
})

type ProjectFormData = z.infer<typeof projectSchema>

const memberSchema = z.object({
  user_id: z.coerce.number({ error: '请选择用户' }),
  role_id: z.coerce.number({ error: '请选择角色' }),
})

type MemberFormData = z.infer<typeof memberSchema>

export default function MyProjectsPage() {
  useDocumentTitle('我的项目')
  const navigate = useNavigate()
  const { user, setProjects, setCurrentProject, hasPerm } = useAuthStore()
  const canCreate = hasPerm('project:self_create') || hasPerm('project:create') || hasPerm('*')

  const { data, isLoading, isError, error, refetch } = useApi<Project[]>(
    (signal) => api.get<unknown, Project[]>('/projects', { signal }),
    { deps: [], initialData: [] },
  )

  const [drawer, setDrawer] = useState(false)
  const [editing, setEditing] = useState<Project | null>(null)
  const [saving, setSaving] = useState(false)

  const [membersOpen, setMembersOpen] = useState(false)
  const [members, setMembers] = useState<any[]>([])
  const [users, setUsers] = useState<any[]>([])
  const [roles, setRoles] = useState<any[]>([])
  const [activeProject, setActiveProject] = useState<Project | null>(null)

  const [inviteOpen, setInviteOpen] = useState(false)
  const [inviteUsageLimit, setInviteUsageLimit] = useState(1)
  const [inviteExpiresAt, setInviteExpiresAt] = useState('')
  const [inviteSaving, setInviteSaving] = useState(false)
  const [inviteUrl, setInviteUrl] = useState('')

  const {
    register,
    handleSubmit,
    formState: { errors },
    reset,
  } = useForm<ProjectFormData>({
    resolver: zodFormResolver(projectSchema),
  })

  const {
    handleSubmit: handleMemberSubmit,
    formState: { errors: memberErrors },
    reset: resetMember,
    setValue: setMemberValue,
    watch: watchMember,
  } = useForm<MemberFormData>({
    resolver: zodFormResolver(memberSchema),
  })
  const memberUserId = watchMember('user_id')
  const memberRoleId = watchMember('role_id')

  const syncProjectSwitcher = useCallback(async () => {
    const visible: any = await api.get('/projects')
    setProjects(Array.isArray(visible) ? visible : [])
  }, [setProjects])

  const isOwner = (project: Project) => Boolean(user && project.owner_id === user.id)

  const doSave = async (vals: ProjectFormData) => {
    setSaving(true)
    try {
      if (editing?.id) {
        await api.put(`/projects/${editing.id}`, vals)
        toast.success('项目已更新')
      } else {
        await api.post('/projects', vals)
        toast.success('项目已创建')
      }
      setDrawer(false)
      setEditing(null)
      await syncProjectSwitcher()
      refetch()
    } finally {
      setSaving(false)
    }
  }

  const doDelete = async (id: number) => {
    await api.delete(`/projects/${id}`)
    await syncProjectSwitcher()
    toast.success('项目已停用')
    refetch()
  }

  const enterProject = (project: Project) => {
    if (project.status !== 1) {
      toast.error('已停用项目不可直接进入，请先重新启用')
      return
    }
    if (Array.isArray(data) && data.length > 0 && !useAuthStore.getState().projects.some((p) => p.id === project.id)) {
      setProjects(data)
    }
    clearApiCache()
    queryClient.removeQueries({ predicate: (q) => String(q.queryKey[0]).startsWith('liquid-') })
    const workspace = useLiquidStore.getState()
    workspace.setActiveRunId('')
    workspace.setOnboardingOpen(false)
    setCurrentProject(project.id)
    navigate('/v3/workspace')
  }

  const openMembers = async (project: Project) => {
    setActiveProject(project)
    resetMember({ user_id: undefined as any, role_id: undefined as any })
    try {
      const [mRes, uRes, rRes]: any[] = await Promise.all([
        api.get(`/projects/${project.id}/members`),
        fetchUsers(),
        fetchRoles(),
      ])
      setMembers(mRes || [])
      setUsers(Array.isArray(uRes) ? uRes : (uRes as any)?.items || [])
      setRoles(Array.isArray(rRes) ? rRes : (rRes as any)?.items || [])
    } catch {
      toast.error('获取成员数据失败')
    }
    setMembersOpen(true)
  }

  const doAddMember = async (vals: MemberFormData) => {
    try {
      await api.post(`/projects/${activeProject?.id}/members`, vals)
      toast.success('已邀请，同事登录后即可看到该项目')
      const mRes: any = await api.get(`/projects/${activeProject?.id}/members`)
      setMembers(mRes || [])
      resetMember({ user_id: undefined as any, role_id: undefined as any })
    } catch {
      toast.error('邀请失败')
    }
  }

  const doRemoveMember = async (userId: number) => {
    await api.delete(`/projects/${activeProject?.id}/members/${userId}`)
    toast.success('已移除')
    const mRes: any = await api.get(`/projects/${activeProject?.id}/members`)
    setMembers(mRes || [])
  }

  const doCreateInvite = async () => {
    if (!activeProject) return
    setInviteSaving(true)
    try {
      const expires_at = inviteExpiresAt ? new Date(inviteExpiresAt).toISOString() : null
      const created = await createProjectInvite(activeProject.id, {
        usage_limit: Math.max(1, inviteUsageLimit),
        expires_at,
      })
      setInviteUrl(created.url || '')
      toast.success('邀请链接已生成')
    } catch {
      toast.error('生成邀请链接失败')
    } finally {
      setInviteSaving(false)
    }
  }

  const copyInviteUrl = async () => {
    try {
      await navigator.clipboard.writeText(inviteUrl)
      toast.success('邀请链接已复制')
    } catch {
      toast.error('复制失败，请手动选择复制')
    }
  }

  const openCreate = async () => {
    reset({ code: '', name: '', description: '' })
    setEditing(null)
    setDrawer(true)
  }

  const openEdit = (r: Project) => {
    setEditing(r)
    reset({ code: r.code, name: r.name, description: r.description || '' })
    setDrawer(true)
  }

  const columns: DataTableColumn<Project>[] = [
    {
      key: 'name',
      header: '项目',
      className: 'min-w-[180px]',
      render: (r) => (
        <div className="flex flex-col">
          <span className="font-medium">{r.name}</span>
          <span className="text-xs text-muted-foreground">{r.code}</span>
        </div>
      ),
    },
    {
      key: 'description',
      header: '描述',
      className: 'hidden md:table-cell max-w-[320px] truncate',
      render: (r) => r.description || '-',
    },
    {
      key: 'owner',
      header: '角色',
      className: 'w-[100px]',
      render: (r) => (
        <Badge tone={isOwner(r) ? 'success' : 'neutral'}>
          {isOwner(r) ? '负责人' : '成员'}
        </Badge>
      ),
    },
    {
      key: 'status',
      header: '状态',
      className: 'w-[80px]',
      render: (r) => (
        <Badge tone={r.status === 1 ? 'success' : 'neutral'}>
          {r.status === 1 ? '启用' : '停用'}
        </Badge>
      ),
    },
    {
      key: 'actions',
      header: '操作',
      className: 'w-[220px]',
      render: (r) => (
        <div className="flex items-center gap-2">
          <Button size="sm" onClick={() => enterProject(r)} data-icon="inline-start">
            <ArrowRight />
            进入
          </Button>
          {isOwner(r) && (
            <>
              <Button size="sm" variant="secondary" onClick={() => openMembers(r)} data-icon="inline-start">
                <Users />
                成员
              </Button>
              <Button size="sm" variant="secondary" onClick={() => openEdit(r)} data-icon="inline-start">
                <Edit />
                编辑
              </Button>
              <AlertDialog>
                <AlertDialogTrigger asChild>
                  <Button size="sm" variant="danger" aria-label={`停用项目 ${r.name}`}>
                    <Trash2 />
                  </Button>
                </AlertDialogTrigger>
                <AlertDialogContent>
                  <AlertDialogHeader>
                    <AlertDialogTitle>确定停用此项目？</AlertDialogTitle>
                    <AlertDialogDescription>
                      项目「{r.name}」将从项目切换器移除并停止使用；历史数据和审计记录仍会保留。
                    </AlertDialogDescription>
                  </AlertDialogHeader>
                  <AlertDialogFooter>
                    <AlertDialogCancel>取消</AlertDialogCancel>
                    <AlertDialogAction variant="destructive" onClick={() => void doDelete(r.id)}>
                      停用
                    </AlertDialogAction>
                  </AlertDialogFooter>
                </AlertDialogContent>
              </AlertDialog>
            </>
          )}
        </div>
      ),
    },
  ]

  return (
    <GlassPanel className="space-y-5 p-5 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">我的项目</h1>
          <p className="lg-muted text-xs">创建或进入项目空间，配置专属测试包、目标环境与版本验收工作台</p>
        </div>
        <div className="flex items-center gap-2">
          <GlassButton size="sm" onClick={refetch}>
            <RotateCcw className="size-3.5" aria-hidden="true" />
            <span>刷新</span>
          </GlassButton>
          {canCreate && (
            <GlassButton variant="primary" size="sm" onClick={openCreate}>
              <Plus className="size-3.5" aria-hidden="true" />
              <span>新建项目</span>
            </GlassButton>
          )}
        </div>
      </div>

      <AsyncState
        isLoading={isLoading}
        isError={isError}
        error={error}
        data={data}
        onRetry={refetch}
        emptyTitle="暂无项目"
        emptyDescription={canCreate ? '创建你的第一个项目，开始使用测试平台功能' : '请联系管理员将你加入项目'}
        emptyAction={canCreate ? { label: '新建项目', onClick: openCreate } : undefined}
        skeletonType="table"
        loadingRows={4}
      >
        {() => (
          <div className="glass-sub overflow-hidden rounded-2xl p-2">
            <DataTable columns={columns} data={data ?? []} rowKey={(r) => r.id} loading={isLoading} loadingRows={4} />
          </div>
        )}
      </AsyncState>

      <Dialog open={drawer} onOpenChange={(open) => { if (!open) { setDrawer(false); setEditing(null) } }}>
        <DialogContent className="sm:max-w-[480px]">
          <DialogHeader>
            <DialogTitle>{editing?.id ? '编辑项目' : '新建项目'}</DialogTitle>
            <DialogDescription>
              {editing?.id ? '修改项目信息' : '创建后你将自动成为项目负责人'}
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleSubmit(doSave)} className="flex flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="project-code" className="text-sm font-medium">项目编码</label>
              <Input
                id="project-code"
                placeholder="如：myapp"
                disabled={!!editing?.id}
                {...register('code')}
                className={cn(errors.code && 'border-destructive')}
                aria-describedby={errors.code ? 'project-code-error' : undefined}
              />
              {errors.code && <span id="project-code-error" className="text-xs text-destructive">{errors.code.message}</span>}
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="project-name" className="text-sm font-medium">项目名称</label>
              <Input
                id="project-name"
                placeholder="项目显示名"
                {...register('name')}
                className={cn(errors.name && 'border-destructive')}
                aria-describedby={errors.name ? 'project-name-error' : undefined}
              />
              {errors.name && <span id="project-name-error" className="text-xs text-destructive">{errors.name.message}</span>}
            </div>
            <div className="flex flex-col gap-1.5">
              <label htmlFor="project-description" className="text-sm font-medium">描述</label>
              <Textarea id="project-description" placeholder="项目说明" rows={3} {...register('description')} />
            </div>
          </form>
          <DialogFooter>
            <Button variant="secondary" onClick={() => { setDrawer(false); setEditing(null) }}>
              取消
            </Button>
            <Button disabled={saving} onClick={() => handleSubmit(doSave)()} data-icon="inline-start">
              {saving && <Loader2 className="animate-spin" />}
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Sheet open={membersOpen} onOpenChange={(open) => { if (!open) { setMembersOpen(false); setActiveProject(null) } }}>
        <SheetContent side="right" className="w-full sm:max-w-[600px]">
          <SheetHeader>
            <SheetTitle>{activeProject?.name} — 邀请同事</SheetTitle>
            <SheetDescription>输入同事的用户名或邮箱邀请加入项目（同事需先注册账号）</SheetDescription>
          </SheetHeader>
          <div className="flex flex-1 flex-col gap-4 overflow-y-auto py-4">
            <form onSubmit={handleMemberSubmit(doAddMember)} className="flex flex-wrap items-end gap-2">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="member-user" className="text-sm font-medium">选择用户</label>
                <Select
                  value={memberUserId ? String(memberUserId) : undefined}
                  onValueChange={(v) => setMemberValue('user_id', Number(v), { shouldValidate: true })}
                >
                  <SelectTrigger id="member-user" className="w-[200px]" aria-label="选择用户">
                    <SelectValue placeholder="选择用户" />
                  </SelectTrigger>
                  <SelectContent>
                    {users.map((u: any) => (
                      <SelectItem key={u.id} value={String(u.id)}>
                        {u.nickname || u.username}（{u.username}）
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {memberErrors.user_id && (
                  <span className="text-xs text-destructive">{memberErrors.user_id.message}</span>
                )}
              </div>
              <div className="flex flex-col gap-1.5">
                <label htmlFor="member-role" className="text-sm font-medium">角色</label>
                <Select
                  value={memberRoleId !== undefined ? String(memberRoleId) : undefined}
                  onValueChange={(v) => setMemberValue('role_id', Number(v), { shouldValidate: true })}
                >
                  <SelectTrigger id="member-role" className="w-[160px]" aria-label="选择角色">
                    <SelectValue placeholder="选择角色" />
                  </SelectTrigger>
                  <SelectContent>
                    {roles.map((r: any) => (
                      <SelectItem key={r.id} value={String(r.id)}>{r.name}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {memberErrors.role_id && (
                  <span className="text-xs text-destructive">{memberErrors.role_id.message}</span>
                )}
              </div>
              <Button type="submit" size="sm" data-icon="inline-start">
                <Plus />
                邀请
              </Button>
              {activeProject && isOwner(activeProject) && (
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setInviteUrl('')
                    setInviteUsageLimit(1)
                    setInviteExpiresAt('')
                    setInviteOpen(true)
                  }}
                  data-icon="inline-start"
                >
                  <Link2 />
                  生成邀请链接
                </Button>
              )}
            </form>

            <div className="rounded-xl border bg-card text-sm">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>用户</TableHead>
                    <TableHead>角色</TableHead>
                    <TableHead className="w-[80px]">操作</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {members.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={3} className="py-6 text-center text-muted-foreground">
                        暂无成员，邀请你的同事吧
                      </TableCell>
                    </TableRow>
                  ) : (
                    members.map((m: any) => (
                      <TableRow key={m.user_id}>
                        <TableCell>{m.username}</TableCell>
                        <TableCell><Badge tone="neutral">{m.role_name || '默认'}</Badge></TableCell>
                        <TableCell>
                          <AlertDialog>
                            <AlertDialogTrigger asChild>
                              <Button size="sm" variant="danger" aria-label={`从项目中移除用户 ${m.username}`}>
                                <Trash2 />
                              </Button>
                            </AlertDialogTrigger>
                            <AlertDialogContent>
                              <AlertDialogHeader>
                                <AlertDialogTitle>确定移除？</AlertDialogTitle>
                                <AlertDialogDescription>将从项目中移除用户「{m.username}」。</AlertDialogDescription>
                              </AlertDialogHeader>
                              <AlertDialogFooter>
                                <AlertDialogCancel>取消</AlertDialogCancel>
                                <AlertDialogAction variant="destructive" onClick={() => void doRemoveMember(m.user_id)}>
                                  移除
                                </AlertDialogAction>
                              </AlertDialogFooter>
                            </AlertDialogContent>
                          </AlertDialog>
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </div>
          </div>
        </SheetContent>
      </Sheet>

      <Dialog open={inviteOpen} onOpenChange={(open) => { if (!open) { setInviteOpen(false) } }}>
        <DialogContent className="sm:max-w-[480px]">
          <DialogHeader>
            <DialogTitle>生成项目邀请链接</DialogTitle>
            <DialogDescription>
              同事打开链接注册后会自动加入「{activeProject?.name}」
            </DialogDescription>
          </DialogHeader>
          {inviteUrl ? (
            <div className="flex items-center gap-2 rounded-lg border bg-muted p-3">
              <Link2 className="size-4 shrink-0 text-muted-foreground" />
              <code className="min-w-0 flex-1 break-all font-mono text-xs">{inviteUrl}</code>
              <Button size="sm" variant="secondary" onClick={() => void copyInviteUrl()} data-icon="inline-start">
                <Copy />
                复制
              </Button>
            </div>
          ) : (
            <div className="flex flex-col gap-4">
              <div className="flex flex-col gap-1.5">
                <label htmlFor="invite-usage-limit" className="text-sm font-medium">可注册次数</label>
                <Input
                  id="invite-usage-limit"
                  type="number"
                  min={1}
                  value={inviteUsageLimit}
                  onChange={(e) => setInviteUsageLimit(Number(e.target.value) || 1)}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <label htmlFor="invite-expires-at" className="text-sm font-medium">过期时间（可选）</label>
                <Input
                  id="invite-expires-at"
                  type="datetime-local"
                  value={inviteExpiresAt}
                  onChange={(e) => setInviteExpiresAt(e.target.value)}
                />
                <p className="text-xs text-muted-foreground">留空表示永不过期</p>
              </div>
            </div>
          )}
          <DialogFooter>
            {inviteUrl ? (
              <Button onClick={() => setInviteOpen(false)}>完成</Button>
            ) : (
              <>
                <Button variant="secondary" onClick={() => setInviteOpen(false)}>取消</Button>
                <Button disabled={inviteSaving} onClick={() => void doCreateInvite()} data-icon="inline-start">
                  {inviteSaving && <Loader2 className="animate-spin" />}
                  生成
                </Button>
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </GlassPanel>
  )
}
