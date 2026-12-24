import { useState } from 'react'
import { Terminal } from 'lucide-react'
import { toast } from 'sonner'
import { runSandboxProbe, runStandaloneSandboxProbe, type SandboxProbeResultData } from '../api'
import { GlassBadge, GlassButton, GlassModal } from '../primitives'
import { useLiquidStore } from '../store'

const DEFAULT_PROBE = `emit_trace(
    "sandbox-health",
    thought="AST 审计沙盒探针连通性核验",
    action={"kind": "code_act_sandbox", "check": "origin_guard"},
    observation={"status": "ok"},
    status="PASS",
)
print("sandbox probe ok")`

interface Props {
  open: boolean
  sessionId: string
  versionId?: string
  onClose: () => void
  onCompleted: (sessionId?: string) => void
}

export function SandboxProbeModal({ open, sessionId, versionId, onClose, onCompleted }: Props) {
  const { activePackSlug, activeEnvName } = useLiquidStore()
  const [code, setCode] = useState(DEFAULT_PROBE)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<SandboxProbeResultData | null>(null)

  const handleRun = async () => {
    setRunning(true)
    try {
      const res = sessionId
        ? await runSandboxProbe(sessionId, { code, timeout_seconds: 30 })
        : await runStandaloneSandboxProbe({
            pack_slug: activePackSlug,
            environment: activeEnvName || 'test',
            code,
            timeout_seconds: 30,
            version_id: versionId || undefined,
          })
      setResult(res)
      onCompleted(res.session_id || sessionId)
      if (res.outcome === 'PASS') toast.success(`沙盒探针通过（${res.duration_ms}ms），轨迹已持久化`)
      else toast.error(`沙盒探针结果：${res.outcome} ${res.blocked_reason || ''}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '执行沙盒探针失败')
    } finally {
      setRunning(false)
    }
  }

  return (
    <GlassModal open={open} title="受控 Code-Act 沙盒探针（AST 白名单 + 目标域名硬围栏）" onClose={onClose}>
      <div className="space-y-3 text-xs">
        <p className="lg-muted">
          允许导入白名单库（httpx / playwright / websockets / json / re），禁止 os/subprocess/文件写入，越权外网请求自动拦截。
        </p>
        <textarea
          aria-label="Code-Act 沙盒代码"
          rows={7}
          value={code}
          onChange={(e) => setCode(e.target.value)}
          className="w-full rounded-2xl p-3 font-mono text-xs focus:outline-none"
          style={{ background: 'var(--lg-code-bg)' }}
        />
        {result && (
          <div className="glass-sub space-y-1.5 rounded-2xl p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold">运行结果：{result.run_id}</span>
              <GlassBadge tone={result.outcome === 'PASS' ? 'success' : result.outcome === 'BLOCKED' ? 'warning' : 'danger'}>
                {result.outcome} · {result.duration_ms}ms
              </GlassBadge>
            </div>
            {result.blocked_reason && (
              <div style={{ color: 'var(--lg-danger)' }}>{result.blocked_reason}</div>
            )}
            {result.stdout && (
              <pre className="max-h-28 overflow-auto rounded-xl p-2 font-mono" style={{ background: 'var(--lg-code-bg)' }}>
                {result.stdout}
              </pre>
            )}
          </div>
        )}
        <div className="flex justify-end gap-2">
          <GlassButton size="sm" onClick={onClose}>关闭</GlassButton>
          <GlassButton variant="primary" size="sm" disabled={running} onClick={() => void handleRun()}>
            <Terminal className="size-3.5" aria-hidden="true" />
            <span>{running ? '沙盒执行中…' : '运行 AST 审计探针'}</span>
          </GlassButton>
        </div>
      </div>
    </GlassModal>
  )
}
