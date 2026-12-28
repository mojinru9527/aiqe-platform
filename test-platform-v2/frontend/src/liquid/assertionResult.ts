type Assertion = { status?: unknown; passed?: unknown }

const results = {
  PASS: { code: 'PASS', label: '通过', tone: 'success' },
  FAIL: { code: 'FAIL', label: '失败', tone: 'danger' },
  BLOCKED: { code: '缺证', label: '缺证', tone: 'warning' },
  SKIPPED: { code: '跳过', label: '跳过', tone: 'warning' },
} as const

export function assertionResult(a: Assertion) {
  if (a.status === 'BLOCKED' || a.status === 'SKIPPED') return results[a.status]
  if (a.status === 'FAIL' || a.passed === false) return results.FAIL
  if (a.status === 'PASS' || a.passed === true) return results.PASS
  return results.BLOCKED
}

export function assertionCounts(assertions: Assertion[]) {
  const counts = { failed: 0, blocked: 0, skipped: 0 }
  for (const assertion of assertions) {
    const status = assertionResult(assertion)
    if (status === results.FAIL) counts.failed += 1
    if (status === results.BLOCKED) counts.blocked += 1
    if (status === results.SKIPPED) counts.skipped += 1
  }
  return counts
}

export function assertionLabel(a: { label?: unknown; expected?: unknown }, index: number) {
  if (a.label) return String(a.label)
  if (a.expected == null || a.expected === '') return '断言 #' + (index + 1)
  return typeof a.expected === 'object' ? JSON.stringify(a.expected) : String(a.expected)
}
