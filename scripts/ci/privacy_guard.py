"""AIQE Repository Privacy & Compliance Guard.

Blocks accidental commits of:
- Private business packs (`packs/local/` or internal business domains)
- Internal/production company domains, private customer names, or personal emails
- Sensitive binary/evidence/archive files (`.tgz`, `.xmind`, `.docx`, SSO captures, work-logs, backups)

Run in CI (`.github/workflows/main-quality-gate.yml`) and pre-push hooks:
    python scripts/ci/privacy_guard.py
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN_PATH_PREFIXES = (
    "产品需求/",
    "_review_tools/",
    "work-logs/",
    "test-platform-v2/work-logs/",
    "test-platform-v2/backend/backups/",
    "packs/local/",
    "packs/cameltv-sports/",
    "packs/futurewayu/",
    "docs/sports-qa/",
    "docs/aiqe/evidence/",
    "docs/aiqe/v1.6/evidence/",
    "test-platform-v2/tests/api-testing/",
)

FORBIDDEN_EXTENSIONS = (".tgz", ".xmind", ".docx", ".ovpn", ".pem", ".key")

FORBIDDEN_NAME_PATTERNS = (
    re.compile(r"^sso_.*\.(?:png|jpg|jpeg|html|htm)$", re.IGNORECASE),
    re.compile(r"knowledge_source_snapshot_.*\.csv$", re.IGNORECASE),
)

# Encoded via char-joined fragments only to avoid self-matching, while still readable for maintainers.
FORBIDDEN_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("internal_elelive_domain", re.compile(r"\belelive\.(?:cn|net|tv)\b", re.IGNORECASE)),
    (
        "internal_business_domain",
        re.compile(
            r"\b(?:camel1\.(?:tv|live|to)|cameltv\.live|camel2\.live|camelscore\.(?:live|id)|"
            r"goals365\.live|camellofutbol\.com|bball\.is|camellive\.(?:is|com)|"
            r"swiftbugs\.cn|xinyuwadao\.com|cameltv-test-platform1\.vercel\.app|"
            r"test-platform\.up\.railway\.app)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "personal_email",
        re.compile(
            r"\b(?:2602997810@qq\.com|mojinru9527@gmail\.com|camelsportstv@gmail\.com|"
            r"camellivefeedback@gmail\.com)\b",
            re.IGNORECASE,
        ),
    ),
    ("private_customer_brand", re.compile(r"(?:未来娃屿|futurewayu)", re.IGNORECASE)),
)
PACKS_FORBIDDEN_DOC_PATTERN = re.compile(
    r"(?:cameltv-openapi\.yaml|camel1tv-线上站点探索报告)",
    re.IGNORECASE,
)

# Tier-2 Decoupling Boundary: platform-generic core modules must stay 100% free of business-specific
# brand strings, selectors, or product names so new business projects never couple into platform core.
DECOUPLED_CORE_PREFIXES = (
    "test-platform-v2/backend/app/qa_agent/primitives/",
    "test-platform-v2/backend/app/qa_agent/engine/",
    "test-platform-v2/backend/app/qa_agent/orchestrator.py",
    "test-platform-v2/backend/app/qa_agent/orchestrator_service.py",
    "test-platform-v2/backend/app/qa_agent/react_tools.py",
    "test-platform-v2/backend/app/qa_agent/runtime_heal.py",
    "test-platform-v2/backend/app/qa_agent/resilience.py",
    "test-platform-v2/backend/app/qa_agent/repro_pack.py",
    "test-platform-v2/backend/app/qa_agent/change_impact.py",
    "test-platform-v2/backend/app/qa_agent/release_governance.py",
    "test-platform-v2/backend/app/qa_agent/code_sandbox.py",
    "test-platform-v2/backend/app/qa_agent/prod_canary.py",
    "test-platform-v2/backend/app/qa_agent/governance_store.py",
    "test-platform-v2/backend/app/qa_agent/acceptance_engine.py",
    "test-platform-v2/backend/app/qa_agent/adversarial_playbooks.py",
    "test-platform-v2/backend/app/qa_agent/eval_revision.py",
    "test-platform-v2/backend/app/qa_agent/root_cause_drilldown.py",
    "test-platform-v2/backend/app/qa_agent/defect_ledger.py",
    "test-platform-v2/backend/app/qa_agent/dual_attribution.py",
    "test-platform-v2/backend/app/models/qa_governance.py",
    "test-platform-v2/backend/app/api/v1/qa_agent_orchestrator.py",
    "test-platform-v2/backend/app/api/v1/qa_agent_governance.py",
    "test-platform-v2/backend/app/api/v1/qa_agent_runs.py",
    "test-platform-v2/backend/app/api/v1/qa_agent_senior.py",
    "test-platform-v2/backend/app/core/target_env.py",
    "test-platform-v2/backend/app/seed.py",
    "test-platform-v2/backend/app/services/mail_service.py",
    "test-platform-v2/frontend/src/",
)
DECOUPLED_FORBIDDEN_PATTERN = re.compile(
    r"(?:cameltv|camellive|camel\s*支持|bball1|g3_tv|konfi|newsSportTab|grouped-match-item-live|Test5\s*客服)",
    re.IGNORECASE,
)

TEXT_SUFFIXES = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".yml", ".yaml", ".md", ".txt",
    ".example", ".sh", ".ps1", ".bat", ".html", ".htm", ".css", ".toml", ".ini", ".cfg",
}

SELF_EXEMPT = {
    "scripts/ci/privacy_guard.py",
    "scripts/aiqe/scan_credentials.py",
    "scripts/git/test-secret-scan.sh",
}


def _candidate_files() -> list[str]:
    tracked = subprocess.check_output(
        ["git", "-C", str(ROOT), "-c", "core.quotePath=false", "ls-files"],
        text=True,
        encoding="utf-8",
    ).splitlines()
    untracked = subprocess.check_output(
        ["git", "-C", str(ROOT), "-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard"],
        text=True,
        encoding="utf-8",
    ).splitlines()
    return sorted({f for f in (*tracked, *untracked) if (ROOT / f).is_file()})


def run_guard() -> list[str]:
    violations: list[str] = []
    for rel in _candidate_files():
        norm = rel.replace("\\", "/")
        if norm in SELF_EXEMPT:
            continue
        for prefix in FORBIDDEN_PATH_PREFIXES:
            if norm.startswith(prefix):
                violations.append(f"[FORBIDDEN_PATH] {norm} (matches {prefix})")
                break
        lower = norm.lower()
        for ext in FORBIDDEN_EXTENSIONS:
            if lower.endswith(ext):
                violations.append(f"[FORBIDDEN_EXT] {norm} ({ext})")
                break
        name = norm.rsplit("/", 1)[-1]
        for pat in FORBIDDEN_NAME_PATTERNS:
            if pat.search(name):
                violations.append(f"[FORBIDDEN_NAME] {norm}")
                break

        path = ROOT / rel
        if path.suffix.lower() not in TEXT_SUFFIXES and name not in {"Jenkinsfile", "CODEOWNERS"}:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pat in FORBIDDEN_CONTENT_PATTERNS:
            m = pat.search(text)
            if m:
                violations.append(f"[{label.upper()}] {norm} -> matched forbidden pattern")
        if norm.startswith("packs/") and PACKS_FORBIDDEN_DOC_PATTERN.search(text):
            violations.append(f"[PACKS_PRIVATE_DOC_LEAK] {norm} -> private doc/spec reference detected in public pack")
        if any(norm.startswith(prefix) for prefix in DECOUPLED_CORE_PREFIXES) and DECOUPLED_FORBIDDEN_PATTERN.search(
            text
        ):
            violations.append(f"[DECOUPLING_BOUNDARY] {norm} -> business coupling string detected in core")
    return violations


def main() -> int:
    violations = run_guard()
    if violations:
        print(f"Privacy guard FAILED with {len(violations)} violation(s):", file=sys.stderr)
        for item in violations[:100]:
            print(f"  - {item}", file=sys.stderr)
        if len(violations) > 100:
            print(f"  ... and {len(violations) - 100} more", file=sys.stderr)
        return 1
    print("Privacy guard PASSED: 0 sensitive paths, archives, domains, or private business leaks detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
