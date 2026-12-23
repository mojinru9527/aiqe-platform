"""Change-Impact Regression Analyzer (100% project-agnostic).

Given a Project Pack plus changed file paths, PR summary, or diff excerpt:
1. Extracts normalized domain/module tokens and classifies change risk tier (LOW/MEDIUM/HIGH/CRITICAL).
2. Ranks impacted Pack v2 scenarios and declarative v1 suites with matched files & reasons.
3. Detects uncovered high/critical risk areas (explicit Senior QA coverage gap alerting).
4. Emits a ready-to-run NL instruction for `understand_and_plan` and seals an SHA256 `impact_proof`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from app.qa_agent.pack_loader import stable_digest, validate_pack_security
from app.qa_agent.risk_policy import compute_effective_risk
from app.qa_agent.schema import ProjectPackConfig, RiskLevel

ChangeRiskTier = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]

_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", re.IGNORECASE)

_PATH_NOISE_TOKENS = frozenset(
    {
        "src",
        "app",
        "lib",
        "pkg",
        "internal",
        "components",
        "component",
        "pages",
        "page",
        "views",
        "view",
        "utils",
        "util",
        "helpers",
        "helper",
        "common",
        "shared",
        "types",
        "index",
        "main",
        "init",
        "ts",
        "tsx",
        "js",
        "jsx",
        "py",
        "go",
        "java",
        "kt",
        "swift",
        "css",
        "scss",
        "less",
        "html",
        "json",
        "yaml",
        "yml",
        "md",
        "txt",
        "test",
        "tests",
        "spec",
        "backend",
        "frontend",
        "client",
        "server",
        "api",
        "v1",
        "v2",
    }
)

_GENERIC_SEMANTIC_HINTS: tuple[tuple[re.Pattern[str], set[str]], ...] = (
    (
        re.compile(r"image|img|media|lazy|thumbnail|banner|图片|媒体|懒加载|视觉", re.IGNORECASE),
        {"media", "image", "news"},
    ),
    (
        re.compile(r"news|article|feed|headline|post|资讯|新闻|文章|列表", re.IGNORECASE),
        {"news", "article", "feed", "readonly"},
    ),
    (
        re.compile(
            r"support|chat|ticket|inbox|isolation|offline|switch|客服|工单|会话|隔离|断网|离线|换号",
            re.IGNORECASE,
        ),
        {"support", "isolation", "offline", "pack-v2"},
    ),
    (
        re.compile(r"auth|login|logout|session|token|oauth|sso|rbac|permission|登录|鉴权|权限|会话", re.IGNORECASE),
        {"auth", "session", "isolation"},
    ),
    (
        re.compile(
            r"pay|payment|billing|checkout|wallet|refund|withdraw|transfer|支付|结算|充值|提现|退款",
            re.IGNORECASE,
        ),
        {"payment", "billing", "checkout"},
    ),
    (re.compile(r"i18n|locale|rtl|translation|lang|多语言|翻译|国际化", re.IGNORECASE), {"i18n", "translation", "rtl"}),
    (
        re.compile(r"mobile|h5|ios|android|safari|responsive|viewport|移动端|适配", re.IGNORECASE),
        {"mobile", "responsive", "cross-end"},
    ),
    (re.compile(r"smoke|home|landing|core|首页|核心|冒烟", re.IGNORECASE), {"smoke", "core"}),
)

_CRITICAL_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "payment_or_money_flow",
        re.compile(
            r"(?:\b(?:pay|payment|payments|billing|withdraw|refund|transfer|wallet)\b|支付|提现|退款|转账)",
            re.IGNORECASE,
        ),
    ),
    (
        "rbac_or_security_boundary",
        re.compile(
            r"(?:\b(?:rbac|permission|permissions|acl|auth[_-]?middleware|crypto|secret)\b|权限|安全边界)",
            re.IGNORECASE,
        ),
    ),
    (
        "destructive_data_op",
        re.compile(r"(?:\b(?:drop[_-]?table|delete[_-]?account|purge|truncate)\b|销毁|删库)", re.IGNORECASE),
    ),
)

_HIGH_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "auth_or_session",
        re.compile(r"(?:\b(?:auth|login|logout|session|token|cookie|sso|oauth)\b|登录|鉴权|会话)", re.IGNORECASE),
    ),
    (
        "account_isolation_or_concurrency",
        re.compile(
            r"(?:\b(?:isolation|multi[_-]?actor|race|concurrent|switch[_-]?account)\b|隔离|并发|换号)",
            re.IGNORECASE,
        ),
    ),
    (
        "offline_or_realtime_transport",
        re.compile(r"(?:\b(?:offline|reconnect|websocket|ws[_-]?client)\b|断网|重连)", re.IGNORECASE),
    ),
    (
        "schema_or_migration",
        re.compile(r"(?:\b(?:alembic|migration|migrations|schema)\b|数据库迁移)", re.IGNORECASE),
    ),
)

_MOBILE_HINT_RE = re.compile(
    r"(?:mobile|h5|ios|android|safari|responsive|viewport|移动端|真机|多端|跨端)",
    re.IGNORECASE,
)


class ImpactRecommendation(BaseModel):
    """Single ranked regression target recommended for a code/requirement change."""

    kind: Literal["pack_v2_scenario", "declarative_suite"]
    target_ref: str
    title: str
    score: int
    risk_level: RiskLevel
    client_targets: list[str] = Field(default_factory=lambda: ["desktop_chromium"])
    matched_tokens: list[str] = Field(default_factory=list)
    matched_files: list[str] = Field(default_factory=list)
    reason: str = ""


class ChangeImpactReport(BaseModel):
    """Structured Senior QA change-impact regression plan & coverage gap report."""

    pack_slug: str
    environment: str = "test"
    change_risk_tier: ChangeRiskTier
    risk_drivers: list[str] = Field(default_factory=list)
    changed_files_count: int = 0
    extracted_domains: list[str] = Field(default_factory=list)
    recommended_scenarios: list[ImpactRecommendation] = Field(default_factory=list)
    recommended_suites: list[ImpactRecommendation] = Field(default_factory=list)
    recommended_clients: list[str] = Field(default_factory=lambda: ["desktop_chromium"])
    uncovered_risk_areas: list[str] = Field(default_factory=list)
    suggested_nl_instruction: str = ""
    impact_proof: str = ""


def _tokenize_domain(text: str, *, include_hints: bool = True) -> set[str]:
    if not text:
        return set()
    expanded = _CAMEL_SPLIT_RE.sub(" ", text)
    raw = set(_TOKEN_RE.findall(expanded.lower()))
    tokens = set(raw)
    for tok in raw:
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", tok):
            for idx in range(len(tok) - 1):
                tokens.add(tok[idx : idx + 2])
    tokens -= _PATH_NOISE_TOKENS
    if include_hints:
        low = text.lower()
        for pat, hints in _GENERIC_SEMANTIC_HINTS:
            if pat.search(low):
                tokens.update(hints)
    return tokens


def _classify_change_risk(
    pack: ProjectPackConfig,
    changed_files: Sequence[str],
    combined_text: str,
    environment: str,
) -> tuple[ChangeRiskTier, list[str]]:
    drivers: list[str] = []
    tier_rank = 0  # 0=LOW, 1=MEDIUM, 2=HIGH, 3=CRITICAL

    # 1. Check Pack TargetBoundary denied paths against changed files
    denied_segments = [
        p.strip("/").lower()
        for p in pack.target_boundary.denied_paths
        if p and p.strip("/")
    ]
    for fpath in changed_files:
        norm_path = "/" + fpath.replace("\\", "/").strip("/").lower()
        path_parts = set(re.findall(r"[a-z0-9]+", _CAMEL_SPLIT_RE.sub(" ", norm_path).lower()))
        for seg in denied_segments:
            if seg in path_parts:
                drivers.append(f"denied_boundary_path:{seg} ({fpath})")
                tier_rank = max(tier_rank, 3)

    # 2. Check CRITICAL semantic patterns
    for label, pat in _CRITICAL_RISK_PATTERNS:
        if pat.search(combined_text):
            drivers.append(f"critical:{label}")
            tier_rank = max(tier_rank, 3)

    # 3. Check HIGH semantic patterns
    for label, pat in _HIGH_RISK_PATTERNS:
        if pat.search(combined_text):
            drivers.append(f"high:{label}")
            tier_rank = max(tier_rank, 2)

    # 4. Blast radius & environment checks
    env_profile = pack.environments.get(environment)
    if env_profile and env_profile.is_production:
        drivers.append("target_environment:production")
        tier_rank = max(tier_rank, 2)
    if len(changed_files) >= 15:
        drivers.append(f"wide_blast_radius:{len(changed_files)}_files")
        tier_rank = max(tier_rank, 2)
    elif len(changed_files) >= 3 or (changed_files and tier_rank == 0):
        non_doc = [
            f
            for f in changed_files
            if not f.lower().endswith((".md", ".txt", ".rst", ".css", ".scss"))
        ]
        if non_doc:
            drivers.append(f"functional_code_change:{len(non_doc)}_file(s)")
            tier_rank = max(tier_rank, 1)
    elif combined_text.strip() and tier_rank == 0:
        drivers.append("requirement_summary_change")
        tier_rank = max(tier_rank, 1)

    tiers: tuple[ChangeRiskTier, ...] = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
    return tiers[tier_rank], sorted(set(drivers))


def _scenario_haystack(pack: ProjectPackConfig, scenario_id: str) -> str:
    sc = pack.scenarios[scenario_id]
    parts = [
        scenario_id,
        sc.name,
        sc.description,
        " ".join(sc.tags),
        " ".join(sc.oracle_refs),
    ]
    for step in sc.steps:
        parts.extend([step.title, step.page_ref, step.control_ref, step.primitive])
        if step.page_ref and step.page_ref in pack.ui_map:
            page_spec = pack.ui_map[step.page_ref]
            parts.extend([page_spec.page_id, page_spec.route, " ".join(page_spec.controls.keys())])
    return " ".join(p for p in parts if p)


def _score_target(
    query_tokens: set[str],
    file_tokens_map: dict[str, set[str]],
    haystack: str,
) -> tuple[int, list[str], list[str]]:
    hay_low = haystack.lower()
    hay_tokens = _tokenize_domain(haystack, include_hints=True)
    overlap = sorted(query_tokens & hay_tokens)
    if not overlap:
        return 0, [], []

    score = len(overlap) * 2
    for tok in overlap:
        if len(tok) >= 3 and tok in hay_low:
            score += 2

    matched_files: list[str] = []
    for fpath, ftoks in file_tokens_map.items():
        if ftoks & hay_tokens:
            matched_files.append(fpath)
    score += min(6, len(matched_files) * 2)
    return score, overlap[:8], matched_files[:8]


def analyze_change_impact(
    pack: ProjectPackConfig,
    *,
    changed_files: Sequence[str] = (),
    change_summary: str = "",
    diff_excerpt: str = "",
    environment: str = "test",
    max_recommendations: int = 5,
) -> ChangeImpactReport:
    """Analyze code/requirement changes against any Project Pack to recommend a regression plan."""
    violations = validate_pack_security(pack)
    if violations:
        raise ValueError("Pack security validation failed: " + "; ".join(violations))

    clean_files = [str(f).strip() for f in changed_files if str(f).strip()]
    clean_summary = (change_summary or "").strip()
    clean_diff = (diff_excerpt or "").strip()
    if not clean_files and not clean_summary and not clean_diff:
        raise ValueError("At least one of changed_files, change_summary, or diff_excerpt must be provided")

    combined_text = "\n".join(part for part in (*clean_files, clean_summary, clean_diff) if part)
    query_tokens = _tokenize_domain(combined_text, include_hints=True)
    file_tokens_map = {f: _tokenize_domain(f, include_hints=True) for f in clean_files}

    risk_tier, risk_drivers = _classify_change_risk(pack, clean_files, combined_text, environment)

    # 1. Rank Pack v2 scenarios
    rec_scenarios: list[ImpactRecommendation] = []
    for sid, sc in pack.scenarios.items():
        hay = _scenario_haystack(pack, sid)
        score, matched_tokens, matched_files = _score_target(query_tokens, file_tokens_map, hay)
        if score >= 2:
            rec_scenarios.append(
                ImpactRecommendation(
                    kind="pack_v2_scenario",
                    target_ref=sid,
                    title=sc.name,
                    score=score,
                    risk_level=sc.risk_level,
                    client_targets=list(sc.target_clients or ["desktop_chromium"]),
                    matched_tokens=matched_tokens,
                    matched_files=matched_files,
                    reason=(
                        f"Matched tokens {matched_tokens[:4]}"
                        + (f" via {len(matched_files)} changed file(s)" if matched_files else "")
                    ),
                )
            )
    rec_scenarios.sort(key=lambda r: (-r.score, r.target_ref))
    rec_scenarios = rec_scenarios[: max(1, int(max_recommendations))]

    # 2. Rank declarative v1 suites (excluding local-mock-only)
    rec_suites: list[ImpactRecommendation] = []
    for sid, suite in pack.suites.items():
        if "local-mock-only" in suite.tags:
            continue
        hay = " ".join([sid, suite.name, suite.description, suite.category, " ".join(suite.tags)])
        score, matched_tokens, matched_files = _score_target(query_tokens, file_tokens_map, hay)
        if score >= 2:
            eff_risk = compute_effective_risk(pack, suite)
            rec_suites.append(
                ImpactRecommendation(
                    kind="declarative_suite",
                    target_ref=sid,
                    title=suite.name,
                    score=score,
                    risk_level=eff_risk,
                    client_targets=["desktop_chromium"],
                    matched_tokens=matched_tokens,
                    matched_files=matched_files,
                    reason=(
                        f"Matched tokens {matched_tokens[:4]}"
                        + (f" via {len(matched_files)} changed file(s)" if matched_files else "")
                    ),
                )
            )
    rec_suites.sort(key=lambda r: (-r.score, r.target_ref))
    rec_suites = rec_suites[: max(1, int(max_recommendations))]

    # 3. Resolve recommended client matrix
    clients: list[str] = []
    for item in rec_scenarios:
        for c in item.client_targets:
            if c not in clients:
                clients.append(c)
    if _MOBILE_HINT_RE.search(combined_text):
        for sc in pack.scenarios.values():
            for c in sc.target_clients:
                if c not in clients and any(k in c.lower() for k in ("mobile", "android", "ios", "h5")):
                    clients.append(c)
        if not any(any(k in c.lower() for k in ("mobile", "android", "ios", "h5")) for c in clients):
            clients.append("mobile_h5")
    if not clients:
        clients = ["desktop_chromium"]

    # 4. Senior QA Coverage Gap Detection
    uncovered: list[str] = []
    covered_tokens: set[str] = set()
    for item in (*rec_scenarios, *rec_suites):
        covered_tokens.update(item.matched_tokens)

    if risk_tier in ("HIGH", "CRITICAL"):
        for drv in risk_drivers:
            if drv.startswith("denied_boundary_path:") or drv.startswith("critical:") or drv.startswith("high:"):
                drv_tokens = _tokenize_domain(drv, include_hints=True) - {
                    "denied",
                    "boundary",
                    "critical",
                    "high",
                    "flow",
                    "money",
                    "code",
                }
                if not (drv_tokens & covered_tokens):
                    uncovered.append(f"UNCOVERED_{risk_tier}_RISK:{drv}")
    if not rec_scenarios and not rec_suites:
        uncovered.append("NO_PACK_SCENARIO_MATCHED:recommend_bounded_react_exploratory_verification")

    # 5. Synthesize ready-to-run NL instruction for orchestrator.understand_and_plan
    if rec_scenarios:
        top_titles = "、".join(r.title for r in rec_scenarios[:2])
        suggested = f"针对本次变更（{clean_summary[:80] or ', '.join(clean_files[:2])}），回归验证：{top_titles}"
    elif rec_suites:
        top_titles = "、".join(r.title for r in rec_suites[:2])
        suggested = f"针对本次变更（{clean_summary[:80] or ', '.join(clean_files[:2])}），回归执行套件：{top_titles}"
    else:
        suggested = f"只读探索核验本次变更影响范围：{clean_summary[:120] or ', '.join(clean_files[:3])}"

    report_data = {
        "pack_slug": pack.slug,
        "environment": environment,
        "change_risk_tier": risk_tier,
        "risk_drivers": risk_drivers,
        "changed_files_count": len(clean_files),
        "extracted_domains": sorted(query_tokens)[:20],
        "recommended_scenarios": [r.model_dump(mode="json") for r in rec_scenarios],
        "recommended_suites": [r.model_dump(mode="json") for r in rec_suites],
        "recommended_clients": clients,
        "uncovered_risk_areas": uncovered,
        "suggested_nl_instruction": suggested,
    }
    report = ChangeImpactReport(
        **report_data,
        impact_proof=stable_digest(report_data),
    )
    return report
