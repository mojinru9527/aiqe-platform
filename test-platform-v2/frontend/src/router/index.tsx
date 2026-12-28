import { lazy, Suspense, useState, type FormEvent, type ReactNode } from 'react'
import { createBrowserRouter, Navigate, useNavigate } from 'react-router'
import { Loader2 } from '@/lib/icons'
import MainLayout from '@/layouts/MainLayout'
import NotFound from '@/pages/NotFound'
import RequireAuth from './guard'
import client from '@/api/client'
import { logoutApi } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { Button, Input } from '@/ui'

const LoginPage = lazy(() => import('@/pages/login'))
const RegisterPage = lazy(() => import('@/pages/register'))
const ForgotPasswordPage = lazy(() => import('@/pages/forgot-password'))
const ResetPasswordPage = lazy(() => import('@/pages/reset-password'))
const MyProjectsPage = lazy(() => import('@/pages/my-projects'))
const LiquidShell = lazy(() => import('@/liquid/LiquidShell'))
const LiquidLandingPage = lazy(() => import('@/liquid/pages/LiquidLandingPage'))
const LiquidAgentWorkspace = lazy(() => import('@/liquid/pages/AgentWorkspacePage'))
const LiquidVersionWorkspace = lazy(() => import('@/liquid/pages/VersionWorkspacePage'))
const LiquidKnowledgePage = lazy(() => import('@/liquid/pages/KnowledgePage'))
const LiquidAutomationsPage = lazy(() => import('@/liquid/pages/AutomationsPage'))
const LiquidReleasesArchivePage = lazy(() => import('@/liquid/pages/ReleasesArchivePage'))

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
  if (!user) return <PageLoader><LiquidLandingPage /></PageLoader>
  return <Navigate to="/v3/workspace" replace />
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

  if (!mustChangePassword) return <Navigate to="/v3/version" replace />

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
      { index: true, element: <Navigate to="/v3/workspace" replace /> },
      { path: 'workspace', element: <PageLoader><LiquidAgentWorkspace /></PageLoader> },
      { path: 'version', element: <PageLoader><LiquidVersionWorkspace /></PageLoader> },
      { path: 'knowledge', element: <PageLoader><LiquidKnowledgePage /></PageLoader> },
      { path: 'automations', element: <PageLoader><LiquidAutomationsPage /></PageLoader> },
      { path: 'releases', element: <PageLoader><LiquidReleasesArchivePage /></PageLoader> },
      { path: 'projects', element: <PageLoader><MyProjectsPage /></PageLoader> },
    ],
  },
  {
    path: '/my-projects',
    element: (
      <RequireAuth>
        <PasswordChangeBoundary>
          <PageLoader><LiquidShell /></PageLoader>
        </PasswordChangeBoundary>
      </RequireAuth>
    ),
    children: [{ index: true, element: <PageLoader><MyProjectsPage /></PageLoader> }],
  },
  {
    path: '/',
    element: (
      <PasswordChangeBoundary>
        <PlatformHomeEntry />
      </PasswordChangeBoundary>
    ),
  },
  {
    path: '/',
    element: (
      <PasswordChangeBoundary>
        <MainLayout />
      </PasswordChangeBoundary>
    ),
    children: [
      // 旧版巨型页已彻底清场，平滑重定向至极简 Agent 工作台与版本验收工作台
      { path: 'tasks', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'reports', element: <Navigate to="/v3/releases" replace /> },
      { path: 'assets', element: <Navigate to="/v3/automations" replace /> },
      { path: 'project-setup', element: <Navigate to="/v3/version" replace /> },
      { path: 'workbench', element: <Navigate to="/v3/workspace" replace /> },
      // (A4 彻底清理) 四大传统手工测试页已合并至 /assets 测试资产库，旧书签平滑重定向
      { path: 'requirement', element: <Navigate to="/assets" replace /> },
      { path: 'requirement/:id/review', element: <Navigate to="/assets" replace /> },
      { path: 'testcase', element: <Navigate to="/assets" replace /> },
      { path: 'testplan', element: <Navigate to="/assets" replace /> },
      { path: 'testplan/:id', element: <Navigate to="/assets" replace /> },
      { path: 'mindmap', element: <Navigate to="/assets" replace /> },
      { path: 'apitest', element: <Navigate to="/assets" replace /> },
      { path: 'uitest', element: <Navigate to="/assets" replace /> },
      { path: 'schedule', element: <Navigate to="/v3/automations" replace /> },
      { path: 'defect', element: <Navigate to="/v3/releases" replace /> },
      { path: 'defect/:id', element: <Navigate to="/v3/releases" replace /> },
      { path: 'system', element: <Navigate to="/v3/version" replace /> },
      { path: 'project', element: <Navigate to="/my-projects" replace /> },
      { path: 'environment', element: <Navigate to="/v3/version" replace /> },
      { path: 'knowledge', element: <Navigate to="/v3/knowledge" replace /> },
      { path: 'ai-config', element: <Navigate to="/v3/version" replace /> },
      { path: 'aiqe/*', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'version-tasks', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'version-tasks/new', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'version-tasks/:taskId', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'sports-qa', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'runs', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'runs/:runId', element: <Navigate to="/v3/workspace" replace /> },
      { path: 'release-bundles', element: <Navigate to="/v3/releases" replace /> },
      { path: 'release-bundles/*', element: <Navigate to="/v3/releases" replace /> },
      { path: 'lanhu-evidence', element: <Navigate to="/v3/knowledge" replace /> },
      { path: 'lanhu-evidence/*', element: <Navigate to="/v3/knowledge" replace /> },
      { path: '*', element: <NotFound /> },
    ],
  },
])
