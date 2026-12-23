import { lazy, Suspense, useState, type FormEvent, type ReactNode } from 'react'
import { createBrowserRouter, Navigate, useNavigate } from 'react-router'
import { Loader2 } from '@/lib/icons'
import MainLayout from '@/layouts/MainLayout'
import NotFound from '@/pages/NotFound'
import RequireAuth, { RequirePermission } from './guard'
import client from '@/api/client'
import { logoutApi } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { Button, Input } from '@/ui'

const LoginPage = lazy(() => import('@/pages/login'))
const RegisterPage = lazy(() => import('@/pages/register'))
const ForgotPasswordPage = lazy(() => import('@/pages/forgot-password'))
const ResetPasswordPage = lazy(() => import('@/pages/reset-password'))
const MyProjectsPage = lazy(() => import('@/pages/my-projects'))
const SchedulePage = lazy(() => import('@/pages/schedule'))
const DefectPage = lazy(() => import('@/pages/defect'))
const EnvironmentPage = lazy(() => import('@/pages/environment'))
const KnowledgePage = lazy(() => import('@/pages/knowledge'))
const AiConfigPage = lazy(() => import('@/pages/ai-config'))
const VersionTaskListPage = lazy(() => import('@/pages/version-tasks/list'))
const VersionTasksPage = lazy(() => import('@/pages/version-tasks'))
const VersionTaskRunPage = lazy(() => import('@/pages/version-tasks/[taskId]'))
const QaTasksPage = lazy(() => import('@/pages/qa-agent/TasksPage'))
const QaReportsPage = lazy(() => import('@/pages/qa-agent/ReportsPage'))
const QaAssetsPage = lazy(() => import('@/pages/qa-agent/AssetsPage'))
const QaProjectSetupPage = lazy(() => import('@/pages/qa-agent/ProjectSetupPage'))
const RunListPage = lazy(() => import('@/pages/runs'))
const RunDetailPage = lazy(() => import('@/pages/runs/detail'))
const LiquidShell = lazy(() => import('@/liquid/LiquidShell'))
const LiquidVersionWorkspace = lazy(() => import('@/liquid/pages/VersionWorkspacePage'))
const LiquidFoundationHome = lazy(() => import('@/liquid/pages/FoundationHome'))

function PageLoader({ children }: { children: ReactNode }) {
  return (
    <Suspense
      fallback={
        <div className="grid min-h-[280px] place-items-center">
          <Loader2 className="size-8 animate-spin text-muted-foreground" />
        </div>
      }
    >
      {children}
    </Suspense>
  )
}

export function PasswordChangeBoundary({ children }: { children: ReactNode }) {
  const mustChangePassword = useAuthStore((state) => state.mustChangePassword)
  if (mustChangePassword) return <Navigate to="/change-password" replace />
  return <>{children}</>
}

function PlatformHomeEntry() {
  const user = useAuthStore((state) => state.user)
  // 方案 A：极简 5 页「资深测试 AI Agent」任务中心为默认首页
  if (!user) return null
  return <Navigate to="/tasks" replace />
}

function ForcedPasswordChangePage() {
  const navigate = useNavigate()
  const mustChangePassword = useAuthStore((state) => state.mustChangePassword)
  const completePasswordChange = useAuthStore((state) => state.completePasswordChange)
  const logout = useAuthStore((state) => state.logout)
  const [oldPassword, setOldPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)

  if (!mustChangePassword) return <Navigate to="/tasks" replace />

  const signOut = async () => {
    await logoutApi().catch(() => undefined)
    logout()
    navigate('/login', { replace: true })
  }

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (pending) return
    if (newPassword.length < 6) {
      setError('新密码至少 6 位')
      return
    }
    if (newPassword !== confirmation) {
      setError('两次输入的新密码不一致')
      return
    }
    setPending(true)
    setError('')
    try {
      await client.post('/auth/change-password', {
        old_password: oldPassword,
        new_password: newPassword,
      })
      completePasswordChange()
      await signOut()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '修改密码失败')
    } finally {
      setPending(false)
    }
  }

  return (
    <main className="grid min-h-screen place-items-center bg-background p-4">
      <section className="w-full max-w-md rounded-xl border bg-card p-6 text-card-foreground">
        <h1 className="text-xl font-semibold tracking-[-0.02em]">首次登录，请修改密码</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          完成修改前，仅可执行修改密码或退出登录。修改成功后需使用新密码重新登录。
        </p>
        <form className="mt-6 space-y-4" onSubmit={submit} noValidate>
          <div className="space-y-1.5">
            <label htmlFor="forced-old-password" className="text-sm font-medium">原密码</label>
            <Input
              id="forced-old-password"
              type="password"
              autoComplete="current-password"
              value={oldPassword}
              onChange={(event) => setOldPassword(event.target.value)}
              required
            />
          </div>
          <div className="space-y-1.5">
            <label htmlFor="forced-new-password" className="text-sm font-medium">新密码</label>
            <Input
              id="forced-new-password"
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
              aria-describedby="forced-password-help"
              required
              minLength={6}
            />
            <p id="forced-password-help" className="text-xs text-muted-foreground">至少 6 位，且不能与原密码相同。</p>
          </div>
          <div className="space-y-1.5">
            <label htmlFor="forced-confirm-password" className="text-sm font-medium">确认新密码</label>
            <Input
              id="forced-confirm-password"
              type="password"
              autoComplete="new-password"
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
              required
            />
          </div>
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <div className="flex flex-col gap-2 sm:flex-row">
            <Button type="submit" className="flex-1" disabled={pending}>
              {pending ? '修改中…' : '修改密码'}
            </Button>
            <Button type="button" variant="secondary" onClick={() => void signOut()} disabled={pending}>
              退出登录
            </Button>
          </div>
        </form>
      </section>
    </main>
  )
}

export const router = createBrowserRouter([
  { path: '/login', element: <PageLoader><LoginPage /></PageLoader> },
  { path: '/register', element: <PageLoader><RegisterPage /></PageLoader> },
  { path: '/forgot-password', element: <PageLoader><ForgotPasswordPage /></PageLoader> },
  { path: '/reset-password', element: <PageLoader><ResetPasswordPage /></PageLoader> },
  {
    path: '/change-password',
    element: <RequireAuth><ForcedPasswordChangePage /></RequireAuth>,
  },
  {
    path: '/v3',
    element: (
      <RequireAuth>
        <PasswordChangeBoundary>
          <PageLoader><LiquidShell /></PageLoader>
        </PasswordChangeBoundary>
      </RequireAuth>
    ),
    children: [
      { index: true, element: <Navigate to="/v3/version" replace /> },
      { path: 'version', element: <PageLoader><LiquidVersionWorkspace /></PageLoader> },
      { path: 'knowledge', element: <PageLoader><LiquidFoundationHome sectionTitle="项目知识库" /></PageLoader> },
      { path: 'automations', element: <PageLoader><LiquidFoundationHome sectionTitle="自动化用例库" /></PageLoader> },
      { path: 'releases', element: <PageLoader><LiquidFoundationHome sectionTitle="版本档案与缺陷账本" /></PageLoader> },
    ],
  },
  {
    path: '/',
    element: (
      <PasswordChangeBoundary>
        <MainLayout />
      </PasswordChangeBoundary>
    ),
    children: [
      { index: true, element: <PlatformHomeEntry /> },
      // ── 极简 5 页「资深测试 AI Agent」核心入口 ──
      { path: 'tasks', element: <PageLoader><QaTasksPage /></PageLoader> },
      { path: 'reports', element: <PageLoader><QaReportsPage /></PageLoader> },
      { path: 'assets', element: <PageLoader><QaAssetsPage /></PageLoader> },
      { path: 'project-setup', element: <PageLoader><QaProjectSetupPage /></PageLoader> },
      { path: 'my-projects', element: <PageLoader><MyProjectsPage /></PageLoader> },
      { path: 'workbench', element: <Navigate to="/tasks" replace /> },
      // (A4 彻底清理) 四大传统手工测试页已合并至 /assets 测试资产库，旧书签平滑重定向
      { path: 'requirement', element: <Navigate to="/assets" replace /> },
      { path: 'requirement/:id/review', element: <Navigate to="/assets" replace /> },
      { path: 'testcase', element: <Navigate to="/assets" replace /> },
      { path: 'testplan', element: <Navigate to="/assets" replace /> },
      { path: 'testplan/:id', element: <Navigate to="/assets" replace /> },
      { path: 'mindmap', element: <Navigate to="/assets" replace /> },
      { path: 'apitest', element: <Navigate to="/assets" replace /> },
      { path: 'uitest', element: <Navigate to="/assets" replace /> },
      { path: 'schedule', element: <PageLoader><SchedulePage /></PageLoader> },
      { path: 'defect', element: <PageLoader><DefectPage /></PageLoader> },
      { path: 'defect/:id', element: <PageLoader><DefectPage /></PageLoader> },
      // (A4 彻底清理) 旧企业级 RBAC 菜单编辑器已收口至项目配置包账号区
      { path: 'system', element: <Navigate to="/project-setup?tab=accounts" replace /> },
      { path: 'project', element: <Navigate to="/my-projects" replace /> },
      { path: 'environment', element: <PageLoader><EnvironmentPage /></PageLoader> },
      { path: 'knowledge', element: <PageLoader><KnowledgePage /></PageLoader> },
      { path: 'ai-config', element: <PageLoader><AiConfigPage /></PageLoader> },
      // (A4 物理清理) 旧 AIQE 9 个治理页已收口删除，旧书签全部平滑重定向不 404
      { path: 'aiqe/noise-rules', element: <Navigate to="/knowledge" replace /> },
      { path: 'aiqe/profiles', element: <Navigate to="/tasks" replace /> },
      { path: 'aiqe/workflows', element: <Navigate to="/tasks" replace /> },
      { path: 'aiqe/quality-gate', element: <Navigate to="/tasks" replace /> },
      { path: 'aiqe/learning', element: <Navigate to="/knowledge" replace /> },
      { path: 'aiqe/platform-matrix', element: <Navigate to="/tasks" replace /> },
      { path: 'aiqe/contracts', element: <Navigate to="/assets" replace /> },
      { path: 'aiqe/impact', element: <Navigate to="/knowledge" replace /> },
      { path: 'aiqe/benchmarks', element: <Navigate to="/tasks" replace /> },
      { path: 'aiqe/*', element: <Navigate to="/tasks" replace /> },
      // DEF-20260905-002：列表页与建任务向导拆为独立路由
      { path: 'version-tasks', element: <PageLoader><VersionTaskListPage /></PageLoader> },
      { path: 'version-tasks/new', element: <PageLoader><VersionTasksPage /></PageLoader> },
      { path: 'version-tasks/:taskId', element: <PageLoader><VersionTaskRunPage /></PageLoader> },
      { path: 'sports-qa', element: <Navigate to="/tasks" replace /> },
      // (batch-336) 执行中心 = 菜单权限点 menu:aiqe_runs 的门禁页面；无权限渲染 403
      {
        path: 'runs',
        element: (
          <RequirePermission code="menu:aiqe_runs">
            <PageLoader><RunListPage /></PageLoader>
          </RequirePermission>
        ),
      },
      {
        path: 'runs/:runId',
        element: (
          <RequirePermission code="menu:aiqe_runs">
            <PageLoader><RunDetailPage /></PageLoader>
          </RequirePermission>
        ),
      },
      // (A4 物理清理) 旧发布单 13 个文件已收口至报告与缺陷台 Markdown 导出，旧链接平滑重定向
      { path: 'release-bundles', element: <Navigate to="/reports" replace /> },
      { path: 'release-bundles/*', element: <Navigate to="/reports" replace /> },
      { path: 'lanhu-evidence', element: <Navigate to="/project-setup?tab=integrations" replace /> },
      { path: 'lanhu-evidence/*', element: <Navigate to="/project-setup?tab=integrations" replace /> },
      { path: '*', element: <NotFound /> },
    ],
  },
])
