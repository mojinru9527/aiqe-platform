import { Link, useLocation, useNavigate } from 'react-router'
import { useDocumentTitle } from '@/hooks/useDocumentTitle'
import LoginForm from '@/components/auth/LoginForm'
import { LiquidAuthShell } from '@/liquid/pages/LiquidAuthShell'

export default function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  useDocumentTitle('登录')
  const onSuccess = () => {
    const from = (location.state as { from?: { pathname: string } })?.from?.pathname || '/v3/version'
    navigate(from === '/' ? '/v3/version' : from, { replace: true })
  }

  return (
    <LiquidAuthShell
      title="登录 AIQE 资深测试平台"
      subtitle="使用账号进入 Apple Liquid Glass v3 版本测试工作台"
      footer={
        <div className="flex flex-col items-center gap-1.5">
          <p className="lg-muted">
            还没有账号？
            <Link to="/register" className="ml-1 font-semibold underline underline-offset-2" style={{ color: 'var(--lg-accent)' }}>
              免费注册
            </Link>
          </p>
          <Link to="/" className="lg-muted hover:opacity-80">
            返回平台概览
          </Link>
        </div>
      }
    >
      <LoginForm onSuccess={onSuccess} />
    </LiquidAuthShell>
  )
}
