import { useEffect } from 'react'
import { Link } from 'react-router'
import { ArrowRight, CheckCircle2, FileCheck2, Moon, Rocket, ShieldCheck, Sparkles, Sun, Terminal } from 'lucide-react'
import { GlassBadge, GlassButton, GlassPanel } from '../primitives'
import { useLiquidStore } from '../store'

const CAPABILITIES = [
  {
    step: '01',
    title: '3 步无痛接入新项目',
    desc: '自动勘探页面路由与控件、解析 PRD / OpenAPI 文档、自动识别资金安全红线并完成四项一键体检。',
    Icon: Rocket,
  },
  {
    step: '02',
    title: '需求拆解与评审基线冻结',
    desc: '按需求自动生成结构化评测集、注入 7 大对抗模式库，支持 Rev1 → Rev2 增量 Diff 与基线评审签名。',
    Icon: FileCheck2,
  },
  {
    step: '03',
    title: '白盒实跑、人工复核与门禁签发',
    desc: '区分 AI 实跑与人工复核证据，开发中需求标记待联调不误报，硬门禁拦截空跑放行，一键导出验收报告。',
    Icon: ShieldCheck,
  },
] as const

const WORKFLOW_STAGES = [
  '1. 需求拆解与覆盖对账',
  '2. 评测集评审冻结',
  '3. AI 实跑 + 人工复核取证',
  '4. 根因下钻与缺陷收敛',
  '5. 门禁签发与验收报告',
]

export default function LiquidLandingPage() {
  const { theme, toggleTheme } = useLiquidStore()

  useEffect(() => {
    document.documentElement.dataset.theme = theme === 'midnight' ? 'midnight-glass' : 'daylight-glass'
  }, [theme])

  return (
    <div
      id="liquid-app"
      className={`${theme === 'midnight' ? 'glass-dark' : 'glass-light'} flex min-h-screen flex-col`}
    >
      <header className="sticky top-0 z-20 px-4 pt-4">
        <div className="glass-panel mx-auto flex max-w-6xl items-center justify-between gap-3 rounded-2xl px-4 py-2.5">
          <div className="flex items-center gap-2.5">
            <div className="glass-btn-primary flex size-8 items-center justify-center rounded-xl text-xs font-bold">
              AQ
            </div>
            <div className="leading-tight">
              <div className="text-sm font-bold tracking-tight">
                AIQE <span className="lg-muted text-xs font-normal">v3.2</span>
              </div>
              <div className="lg-muted text-xs">资深测试 AI 搭档</div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <GlassButton size="sm" onClick={toggleTheme} aria-label="切换液态玻璃主题">
              {theme === 'daylight' ? (
                <Sun className="size-3.5" aria-hidden="true" />
              ) : (
                <Moon className="size-3.5" aria-hidden="true" />
              )}
              <span>{theme === 'daylight' ? '白昼玻璃' : '暗夜玻璃'}</span>
            </GlassButton>
            <Link to="/login" className="glass-pill inline-flex items-center rounded-full px-3.5 py-1.5 text-xs font-semibold">
              登录
            </Link>
            <Link
              to="/register"
              className="glass-btn-primary inline-flex items-center gap-1 rounded-full px-3.5 py-1.5 text-xs font-semibold"
            >
              <span>免费注册</span>
              <ArrowRight className="size-3.5" aria-hidden="true" />
            </Link>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-6xl flex-1 flex-col justify-center space-y-6 px-4 py-10">
        <GlassPanel className="space-y-5 p-7 sm:p-10">
          <div className="flex flex-wrap items-center gap-2">
            <GlassBadge tone="accent">
              <Sparkles className="size-3.5" aria-hidden="true" />
              <span>AIQE 资深测试交付工作台 · Apple Liquid Glass</span>
            </GlassBadge>
            <GlassBadge tone="success">
              <CheckCircle2 className="size-3.5" aria-hidden="true" />
              <span>零空跑放行 · 全链路可审计</span>
            </GlassBadge>
          </div>

          <div className="max-w-3xl space-y-3">
            <h1 className="text-3xl font-bold tracking-tight sm:text-4xl">
              从版本需求出发，把每一次测试变成可证明的发布证据
            </h1>
            <p className="lg-muted text-sm leading-relaxed sm:text-base">
              面向多端 Web / H5 / API / 运营后台的资深测试 AI 平台：覆盖需求拆解、评测基线评审、受控 Code-Act
              沙盒实跑、人工复核留证、跨版本缺陷收敛与硬门禁签发，交付完整可追溯的版本验收报告。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3 pt-1">
            <Link
              to="/login"
              className="glass-btn-primary inline-flex items-center gap-2 rounded-full px-5 py-2.5 text-sm font-semibold"
            >
              <span>登录并开始工作</span>
              <ArrowRight className="size-4" aria-hidden="true" />
            </Link>
            <Link
              to="/register"
              className="glass-pill inline-flex items-center gap-2 rounded-full px-5 py-2.5 text-sm font-semibold"
            >
              <Terminal className="size-4" aria-hidden="true" />
              <span>注册新账号并接入首个项目</span>
            </Link>
          </div>

          <div className="flex flex-wrap gap-2 pt-2">
            {WORKFLOW_STAGES.map((stage) => (
              <span key={stage} className="glass-sub rounded-full px-3 py-1 text-xs font-medium">
                {stage}
              </span>
            ))}
          </div>
        </GlassPanel>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          {CAPABILITIES.map(({ step, title, desc, Icon }) => (
            <GlassPanel key={step} className="space-y-2.5 p-5">
              <div className="flex items-center justify-between">
                <div
                  className="flex size-9 items-center justify-center rounded-xl"
                  style={{ background: 'var(--lg-accent-soft)', color: 'var(--lg-accent)' }}
                >
                  <Icon className="size-4" aria-hidden="true" />
                </div>
                <span className="lg-muted font-mono text-xs font-semibold">STAGE {step}</span>
              </div>
              <h2 className="text-sm font-bold">{title}</h2>
              <p className="lg-muted text-xs leading-relaxed">{desc}</p>
            </GlassPanel>
          ))}
        </div>
      </main>
    </div>
  )
}
