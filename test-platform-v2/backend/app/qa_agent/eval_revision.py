"""Structured Evaluation Suite & Same-Version 3-Way Incremental Diff (Rev 1 -> Rev 2).

Capabilities (100% project-agnostic):
1. Builds structured `EvalSuiteRevision` with a Requirement Coverage Reconciliation Table
   (`covered_points / total_points`) and auto-injected adversarial playbook cases.
2. Computes same-version 3-way incremental diff (`Rev 1 -> Rev 2`) when requirements or PR files
   change mid-sprint, classifying every case into:
   - `UNCHANGED` (inherits prior PASS status & evidence)
   - `MODIFIED` (shows old oracle -> new oracle diff, auto-marked `STALE_NEED_RETEST`)
   - `ADDED` (newly generated cases)
   - `DEPRECATED` (cancelled requirements archived; never blocks release sign-off)
3. One-click execution scope selector: `incremental` (modified + added + stale) vs `full` (all active).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.qa_agent.adversarial_playbooks import match_adversarial_playbooks
from app.qa_agent.eval_depth import (
    ClarificationQuestion,
    build_atomic_lifecycle_and_admin_cases,
    build_clarification_questions,
    build_pack_cross_collision_cases,
)
from app.qa_agent.pack_loader import stable_digest

CaseDiffStatus = Literal["UNCHANGED", "MODIFIED", "ADDED", "DEPRECATED"]
CaseExecStatus = Literal[
    "NOT_RUN",
    "PASS",
    "FAIL",
    "BLOCKED",
    "STALE_NEED_RETEST",
    "DEPRECATED",
    "PENDING_BACKEND",
    "NEEDS_VERIFY",
    "MANUAL_PASS",
    "MANUAL_FAIL",
]
CaseDimension = Literal[
    "functional",
    "lifecycle_ui",
    "admin_ops",
    "domain_cross",
    "security",
    "concurrency",
    "i18n",
    "input_boundary",
    "resilience",
    "media",
    "rate_limit",
]
RequirementDevStatus = Literal["READY", "IN_DEVELOPMENT", "BLOCKED"]
EvidenceSource = Literal["AUTO", "MANUAL", "NONE"]
ReviewStatus = Literal["DRAFT", "REVIEWED_FROZEN"]


class RequirementPoint(BaseModel):
    point_id: str
    text: str
    priority: Literal["P0", "P1", "P2"] = "P1"
    dev_status: RequirementDevStatus = "READY"
    targets: list[str] = Field(default_factory=lambda: ["web", "api"])
    expected_oracle: dict[str, Any] = Field(default_factory=dict)


class EvalCaseItem(BaseModel):
    case_id: str
    dimension: CaseDimension = "functional"
    priority: Literal["P0", "P1", "P2"] = "P1"
    title: str
    preconditions: str = ""
    steps: list[str] = Field(default_factory=list)
    oracle: dict[str, Any] = Field(default_factory=dict)
    playbook_id: str = ""
    requirement_ref: str = ""
    status: CaseExecStatus = "NOT_RUN"
    diff_status: CaseDiffStatus = "ADDED"
    previous_oracle: dict[str, Any] | None = None
    inherited_evidence: dict[str, Any] | None = None
    evidence_source: EvidenceSource = "NONE"
    evidence_note: str = ""
    screenshot_ref: str = ""
    root_cause_card: dict[str, Any] | None = None
    execution_history: list[dict[str, Any]] = Field(default_factory=list)
    blocks_release: bool = True


class CoverageReconciliation(BaseModel):
    total_points: int
    covered_points: int
    coverage_rate: float
    uncovered_point_ids: list[str] = Field(default_factory=list)
    point_to_case_ids: dict[str, list[str]] = Field(default_factory=dict)


class EvalSuiteRevision(BaseModel):
    pack_slug: str
    version_code: str
    revision: int = Field(ge=1)
    title: str = ""
    requirement_points: list[RequirementPoint] = Field(default_factory=list)
    selected_playbooks: list[str] = Field(default_factory=list)
    cases: list[EvalCaseItem] = Field(default_factory=list)
    coverage: CoverageReconciliation
    diff_summary: dict[str, int] = Field(default_factory=dict)
    review_status: ReviewStatus = "DRAFT"
    reviewed_by: str = ""
    reviewed_at: str | None = None
    review_note: str = ""
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    pack_rules_applied: list[str] = Field(default_factory=list)
    source_doc_summary: dict[str, Any] = Field(default_factory=dict)
    rounds_summary: list[dict[str, Any]] = Field(default_factory=list)
    generation_mode: Literal["LLM_FIRST", "DETERMINISTIC_FALLBACK"] = "DETERMINISTIC_FALLBACK"
    model_used: str = ""
    degraded_reason: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    revision_proof: str = ""


_SPLIT_LINE_RE = re.compile(r"[\n;；]+")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:\d+[.)、]|[•\-*])\s*")
_P0_HINT_RE = re.compile(r"(登录|鉴权|权限|越权|隔离|串号|支付|退款|安全|崩溃|主流程|auth|login|security|isolation|pay|critical)", re.I)
_IN_DEV_HINT_RE = re.compile(r"(开发中|未提测|待后端|待联调|待实现|尚未部署|WIP|in[\s_-]?development|pending[\s_-]?backend)", re.I)
_REDLINE_PATH_RE = re.compile(r"(/pay|/payment|/recharge|/withdraw|/refund|/transfer|/delete|/drop|支付|充值|提现|退款|扣费|资金)", re.I)
_URL_PATH_RE = re.compile(r"(/[a-zA-Z0-9_./:-]{2,80})")
_ETAG_HINT_RE = re.compile(r"(etag|if-match|乐观锁|并发覆盖)", re.I)
_INTERACTIVE_HINT_RE = re.compile(
    r"(越权|登录|未登录|普通用户|vip|会员|权益|弹窗|引导|免广告|广告|高清|播放|宽限期|降级|串号|隔离|多账号|rtl|溢出|视觉|交互|切换|展示)",
    re.I,
)
_HOMEPAGE_ONLY_RE = re.compile(r"(首页|首屏|站点|健康|可达|连通|health|ping)", re.I)
_LIFECYCLE_ENTITY_RE = re.compile(
    r"(vip|会员|订阅|权益|套餐|特权|卡券|优惠券|membership|subscription|entitlement)",
    re.I,
)


def _detect_lifecycle_entity(points: Sequence[RequirementPoint]) -> tuple[str, RequirementPoint] | None:
    """Detect whether requirements involve a stateful entitlement/membership entity needing state-machine expansion."""
    for pt in points:
        if _LIFECYCLE_ENTITY_RE.search(pt.text):
            # Skip custom-oracle-only unit fixtures to preserve exact 1:1 diff contracts
            if pt.expected_oracle and set(pt.expected_oracle.keys()) - {"expected_behavior"}:
                continue
            label = "VIP 会员权益" if re.search(r"vip", pt.text, re.I) else "会员/订阅权益"
            return label, pt
    return None


def _build_lifecycle_expansion_cases(
    points: Sequence[RequirementPoint],
    pack_slug: str,
) -> list[EvalCaseItem]:
    """Senior QA 1->N automatic state-machine & frontend display matrix expansion (100% project-agnostic)."""
    detected = _detect_lifecycle_entity(points)
    if not detected:
        return []
    entity, anchor_pt = detected
    specs: list[tuple[str, Literal["P0", "P1", "P2"], str, str, list[str], dict[str, Any]]] = [
        (
            "FUNC-LIFE-ACTIVE",
            "P0",
            f"【状态机·生效态】{entity}开通/赋权后即时生效，刷新与跨端保持一致",
            f"准备已开通生效中的{entity}测试账号（pack={pack_slug}）",
            [
                f"登录处于生效中的{entity}账号，进入核心权益与业务页面",
                "验证专属权益即时可用（无需二次重启），记录接口返回的 status=ACTIVE 与到期时间",
                "执行 F5 刷新、退出重登及 PC/H5 切端，确认生效态与到期时间持久一致",
            ],
            {
                "expected_behavior": f"{entity}生效态即时生效且刷新/重登/跨端持久一致",
                "verifiability": "browser_or_manual",
                "lifecycle_state": "ACTIVE",
                "roles": ["VIP 会员"],
            },
        ),
        (
            "FUNC-LIFE-EXPIRED",
            "P0",
            f"【状态机·过期态】{entity}到期临界点自动降级、前端缓存失效且接口拒绝过期凭证",
            f"准备已过期/即将到期的{entity}测试账号（pack={pack_slug}）",
            [
                f"使用已过期的{entity}账号访问前端权益页与专属功能入口",
                "验证前端立即降级回普通用户态，已缓存的专属特权与正在使用的权益能力即时撤销",
                "直调后端特权接口，确认服务端校验过期时间并返回 403/降级响应，杜绝过期越权",
            ],
            {
                "expected_behavior": f"{entity}到期后自动降级，前端缓存失效且后端拒绝过期凭证",
                "verifiability": "browser_or_manual",
                "lifecycle_state": "EXPIRED",
                "roles": ["已过期会员", "普通用户"],
            },
        ),
        (
            "FUNC-LIFE-RENEWAL",
            "P1",
            f"【状态机·续费与重激活】{entity}生效中续费顺延、过期后重新开通即时恢复",
            f"准备生效中与已过期两类{entity}测试账号（受控测试环境，严禁生产真实扣费，pack={pack_slug}）",
            [
                f"核验生效中账号续费后到期时间在原截止时间基础上正确顺延累加",
                f"核验已过期账号重新激活后状态立即由 EXPIRED 转为 ACTIVE，前端与接口同步恢复特权",
                "验证接口异常/超时场景下不重复扣费且状态最终一致",
            ],
            {
                "expected_behavior": f"{entity}续费顺延与过期重激活状态转换准确无重复扣费",
                "verifiability": "browser_or_manual",
                "lifecycle_state": "RENEWAL",
                "roles": ["VIP 会员", "已过期会员"],
            },
        ),
        (
            "FUNC-LIFE-UI-DISPLAY",
            "P0",
            f"【前端展示状态矩阵】{entity}三态（未开通/生效中/已过期）徽章、到期文案与多页面显示一致",
            f"准备未登录游客、普通用户、生效中{entity}、已过期{entity}四类账号，覆盖 PC 与 H5 视口（pack={pack_slug}）",
            [
                "分别检查顶部导航栏、个人中心、头像/昵称旁的 VIP 徽章与角标展示（未开通隐藏/置灰、生效中亮标+到期日、已过期灰标+续费引导）",
                "检查权益页状态卡片文案与主按钮切换（立即开通 / 生效中·续费 / 已过期·重新开通）",
                "检查核心业务页面（首页/详情页/直播间等）与 PC/H5 移动端展示一致且无样式溢出遮挡",
            ],
            {
                "expected_behavior": f"{entity}在未开通/生效中/已过期三态下前端多位置徽章、卡片与文案完全一致",
                "verifiability": "browser_or_manual",
                "lifecycle_state": "FRONTEND_DISPLAY_MATRIX",
                "roles": ["未登录游客", "普通用户", "VIP 会员", "已过期会员"],
            },
        ),
        (
            "FUNC-LIFE-SWITCH-HYGIENE",
            "P0",
            f"【状态卫生·切号防残留】{entity}退出切换普通/游客账号后前端标识与特权缓存零残留",
            f"同一浏览器会话准备生效中{entity}账号与普通用户账号（pack={pack_slug}）",
            [
                f"先登录生效中{entity}账号，确认前端已展示特权徽章并写入本地状态缓存",
                "点击退出登录并切换为普通账号或未登录游客态，执行页面跳转与浏览器后退",
                "核验头像徽章、权益页卡片与 LocalStorage/Store 缓存 100% 清除，零跨账号特权残留",
            ],
            {
                "expected_behavior": f"{entity}退出切号后前端徽章与本地特权缓存零残留",
                "verifiability": "browser_or_manual",
                "lifecycle_state": "ACCOUNT_SWITCH_HYGIENE",
                "roles": ["VIP 会员", "普通用户", "未登录游客"],
            },
        ),
    ]
    return [
        EvalCaseItem(
            case_id=cid,
            dimension="lifecycle_ui",
            priority=prio,
            title=title,
            preconditions=pre,
            steps=steps,
            oracle=oracle,
            requirement_ref=anchor_pt.point_id,
            status="NOT_RUN",
            diff_status="ADDED",
            blocks_release=prio in ("P0", "P1"),
        )
        for cid, prio, title, pre, steps, oracle in specs
    ]


def _extract_roles(text: str) -> list[str]:
    roles: list[str] = []
    for pat, label in (
        (r"未登录|游客|匿名", "未登录游客"),
        (r"普通用户|非\s*vip|普通账号", "普通用户"),
        (r"vip|会员", "VIP 会员"),
        (r"后台|管理员|运营", "运营后台管理员"),
    ):
        if re.search(pat, text, re.I):
            roles.append(label)
    return roles or ["普通用户"]


def _build_business_case_spec(pt: RequirementPoint, pack_slug: str) -> tuple[str, list[str], dict[str, Any]]:
    """Build concrete business-aware preconditions, steps, and machine-checkable oracle."""
    text = pt.text.strip()
    paths = sorted(set(_URL_PATH_RE.findall(text)))[:5]
    roles = _extract_roles(text)
    is_redline = bool(_REDLINE_PATH_RE.search(text))
    needs_etag = bool(_ETAG_HINT_RE.search(text))
    is_interactive = bool(_INTERACTIVE_HINT_RE.search(text))
    from app.qa_agent.engine.evidence_policy import status_only

    is_homepage_only = bool(_HOMEPAGE_ONLY_RE.search(text)) and not is_interactive and status_only(text)

    has_custom_oracle = bool(pt.expected_oracle) and set(pt.expected_oracle.keys()) != {"expected_behavior"}
    base_oracle = dict(pt.expected_oracle or {"expected_behavior": text})
    if not has_custom_oracle:
        base_oracle.setdefault("expected_behavior", text)
        base_oracle["roles"] = roles
        if paths:
            base_oracle["target_paths"] = paths

    if is_redline:
        if not has_custom_oracle:
            base_oracle["verifiability"] = "redline_guardrail"
            base_oracle["redline_guardrail"] = True
        pre = f"安全护栏已启用（pack={pack_slug}，资金/不可逆路径永久硬锁）"
        steps = [
            f"核验目标高危路径（{', '.join(paths) if paths else '/pay, /recharge, /refund'}）已纳入安全红线拦截表",
            "在受控沙盒护栏中模拟发起受保护写请求，确认在出站前即被 DENIED_PATH_BLOCKED 拦截",
            "确认目标环境零真实扣费/零不可逆写请求发出",
        ]
        return pre, steps, base_oracle

    if re.search(r"已登录|登录后|普通用户|会员|VIP|管理员|多角色|账号切换", text, re.I):
        base_oracle.setdefault("required_roles", [r for r in roles if r != "未登录游客"])

    if needs_etag:
        if not has_custom_oracle:
            base_oracle["verifiability"] = "header_contract"
            base_oracle["require_etag"] = True
        pre = f"目标环境配置接口可达（pack={pack_slug}，角色={'/'.join(roles)}）"
        steps = [
            f"以{'/'.join(roles)}身份读取目标配置资源，核验响应头携带 ETag 版本指纹",
            "构造过期 If-Match / 并发写请求，验证服务端返回 409/412 阻止静默覆盖",
            "核验目标业务语义：" + text[:100],
        ]
        return pre, steps, base_oracle

    if paths and not is_interactive and status_only(text, paths, base_oracle.get("expected_status")):
        if not has_custom_oracle:
            base_oracle["verifiability"] = "http_endpoint"
        pre = f"目标环境已通过 Preflight 体检（pack={pack_slug}，探测路径={', '.join(paths)}）"
        steps = [
            f"向目标接口/页面路径发起只读探测：{', '.join(paths)}",
            "逐一核验只读路径的 HTTP 状态码，不推断业务字段、权限或页面内容",
        ]
        return pre, steps, base_oracle

    if is_homepage_only:
        if not has_custom_oracle:
            base_oracle["verifiability"] = "http_reachability"
        pre = f"目标环境已通过 Preflight 体检（pack={pack_slug}）"
        steps = [
            "访问目标站点首页并采集 HTTP 状态码与首包耗时",
            "确认目标地址直接返回 HTTP 2xx 状态",
        ]
        return pre, steps, base_oracle

    # Business UI / multi-role / permission / state-machine verification -> honest browser_or_manual!
    if not has_custom_oracle:
        base_oracle["verifiability"] = "browser_or_manual"
    pre = f"准备对照角色账号（{' / '.join(roles)}），目标环境可达（pack={pack_slug}）"
    steps = [
        f"按角色分工（{' / '.join(roles)}）进入对应业务页面或接口入口（{pt.point_id}）",
        f"执行并比对业务行为：{text[:110]}",
        "采集真实页面截屏 / 接口响应状态码，确认无越权、无异常报错并留证归档",
    ]
    return pre, steps, base_oracle


def parse_requirement_points(raw_requirements: str | Sequence[dict[str, Any] | RequirementPoint]) -> list[RequirementPoint]:
    """Normalize plain-text or structured requirements into deterministic `RequirementPoint`s."""
    if not isinstance(raw_requirements, str):
        pts: list[RequirementPoint] = []
        for idx, item in enumerate(raw_requirements, start=1):
            if isinstance(item, RequirementPoint):
                pts.append(item.model_copy(deep=True))
            elif isinstance(item, dict):
                pid = str(item.get("point_id") or f"REQ-{idx:02d}").strip()
                txt = str(item.get("text") or "").strip()
                if not txt:
                    continue
                prio = str(item.get("priority") or ("P0" if _P0_HINT_RE.search(txt) else "P1"))
                if prio not in ("P0", "P1", "P2"):
                    prio = "P1"
                oracle = item["expected_oracle"] if isinstance(item.get("expected_oracle"), dict) else {}
                if not oracle:
                    oracle = {"expected_behavior": txt}
                raw_dev = str(item.get("dev_status") or ("IN_DEVELOPMENT" if _IN_DEV_HINT_RE.search(txt) else "READY"))
                dev_status: RequirementDevStatus = raw_dev if raw_dev in ("READY", "IN_DEVELOPMENT", "BLOCKED") else "READY"  # type: ignore[assignment]
                targets = item["targets"] if isinstance(item.get("targets"), list) and item.get("targets") else ["web", "api"]
                pts.append(
                    RequirementPoint(
                        point_id=pid,
                        text=txt,
                        priority=prio,  # type: ignore[arg-type]
                        dev_status=dev_status,
                        targets=[str(t) for t in targets],
                        expected_oracle=oracle,
                    )
                )
        return pts

    lines = [
        _BULLET_PREFIX_RE.sub("", part).strip()
        for part in _SPLIT_LINE_RE.split(raw_requirements or "")
    ]
    clean = [ln for ln in lines if len(ln) >= 2]
    points: list[RequirementPoint] = []
    for idx, text in enumerate(clean, start=1):
        line_priority: Literal["P0", "P1", "P2"] = "P0" if _P0_HINT_RE.search(text) else "P1"
        dev_st: RequirementDevStatus = "IN_DEVELOPMENT" if _IN_DEV_HINT_RE.search(text) else "READY"
        points.append(
            RequirementPoint(
                point_id=f"REQ-{idx:02d}",
                text=text,
                priority=line_priority,
                dev_status=dev_st,
                expected_oracle={"expected_behavior": text},
            )
        )
    return points


def _compute_coverage(points: Sequence[RequirementPoint], cases: Sequence[EvalCaseItem]) -> CoverageReconciliation:
    active_cases = [c for c in cases if c.diff_status != "DEPRECATED"]
    mapping: dict[str, list[str]] = {p.point_id: [] for p in points}
    for c in active_cases:
        if c.requirement_ref and c.requirement_ref in mapping:
            mapping[c.requirement_ref].append(c.case_id)
    covered = sum(1 for ids in mapping.values() if ids)
    total = len(points)
    uncovered = [pid for pid, ids in mapping.items() if not ids]
    rate = round(covered / total, 4) if total > 0 else 1.0
    return CoverageReconciliation(
        total_points=total,
        covered_points=covered,
        coverage_rate=rate,
        uncovered_point_ids=uncovered,
        point_to_case_ids=mapping,
    )


def _seal_revision(rev: EvalSuiteRevision) -> EvalSuiteRevision:
    proof = stable_digest(rev.model_dump(mode="json", exclude={"revision_proof"}))
    return rev.model_copy(update={"revision_proof": proof})


def generate_eval_suite(
    *,
    pack_slug: str,
    version_code: str,
    requirements: str | Sequence[dict[str, Any] | RequirementPoint],
    changed_files: Sequence[str] = (),
    selected_playbooks: Sequence[str] | None = None,
    historical_retest_cases: Sequence[EvalCaseItem] = (),
    pack_business_rules: Sequence[dict[str, Any]] = (),
    source_doc_summary: dict[str, Any] | None = None,
    title: str = "",
    llm_cases: Sequence[EvalCaseItem] = (),
    llm_clarifications: Sequence[ClarificationQuestion] = (),
    generation_mode: Literal["LLM_FIRST", "DETERMINISTIC_FALLBACK"] = "DETERMINISTIC_FALLBACK",
    model_used: str = "",
    degraded_reason: str = "",
) -> EvalSuiteRevision:
    """Generate Rev 1 structured eval suite (LLM-First when supplied, deterministic fallback otherwise)."""
    points = parse_requirement_points(requirements)
    if not points and not changed_files:
        raise ValueError("At least one requirement point or changed_file is required")

    combined_text = " ".join(p.text for p in points)
    matched = match_adversarial_playbooks(combined_text, changed_files=changed_files, include_unmatched=True)
    if selected_playbooks is not None:
        chosen_ids = set(selected_playbooks)
        active_playbooks = [m.playbook for m in matched if m.playbook.playbook_id in chosen_ids]
    else:
        active_playbooks = [m.playbook for m in matched if m.recommended]

    cases: list[EvalCaseItem] = []
    applied_rules: list[str] = []

    if llm_cases:
        seen_ids: set[str] = set()
        covered_refs: set[str] = set()
        for item in llm_cases:
            copied = item.model_copy(deep=True)
            if copied.case_id in seen_ids:
                continue
            seen_ids.add(copied.case_id)
            if copied.requirement_ref:
                covered_refs.add(copied.requirement_ref)
            cases.append(copied)
        # Ensure every requirement point has at least one covering case
        for pt in points:
            if pt.point_id not in covered_refs:
                pre, steps, oracle = _build_business_case_spec(pt, pack_slug)
                cid = f"FUNC-{pt.point_id}"
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    cases.append(
                        EvalCaseItem(
                            case_id=cid,
                            dimension="functional",
                            priority=pt.priority,
                            title=f"需求核验：{pt.text[:120]}",
                            preconditions=pre,
                            steps=steps,
                            oracle=oracle,
                            requirement_ref=pt.point_id,
                            status="NOT_RUN",
                            diff_status="ADDED",
                            blocks_release=pt.priority in ("P0", "P1"),
                        )
                    )
        clarifications = list(llm_clarifications) or build_clarification_questions(
            points,
            pack_rules=pack_business_rules,
            source_doc_summary=source_doc_summary,
        )
    else:
        # 1. Functional cases mapped 1:1 to every requirement point (business-aware!)
        for idx, pt in enumerate(points, start=1):
            pre, steps, oracle = _build_business_case_spec(pt, pack_slug)
            cases.append(
                EvalCaseItem(
                    case_id=f"FUNC-{pt.point_id}",
                    dimension="functional",
                    priority=pt.priority,
                    title=f"需求核验：{pt.text[:120]}",
                    preconditions=pre,
                    steps=steps,
                    oracle=oracle,
                    requirement_ref=pt.point_id,
                    status="NOT_RUN",
                    diff_status="ADDED",
                    blocks_release=pt.priority in ("P0", "P1"),
                )
            )

        # 1.5 Deterministic Senior QA fallback expansion
        cases.extend(build_atomic_lifecycle_and_admin_cases(points, pack_slug, EvalCaseItem))
        cross_cases, applied_rules = build_pack_cross_collision_cases(points, pack_business_rules, pack_slug, EvalCaseItem)
        cases.extend(cross_cases)
        clarifications = build_clarification_questions(
            points,
            pack_rules=pack_business_rules,
            source_doc_summary=source_doc_summary,
        )

    # 2. Adversarial playbook cases
    for pb in active_playbooks:
        for chk in pb.checks:
            cases.append(
                EvalCaseItem(
                    case_id=f"PB-{chk.check_id}",
                    dimension=pb.category,
                    priority=chk.severity,
                    title=chk.title,
                    preconditions=f"启用对抗模式库：{pb.title}",
                    steps=[
                        f"构造对抗测试输入/上下文（{pb.playbook_id}/{chk.check_id}）",
                        "执行只读/受控探测并采集响应头、状态码与观测证据",
                        "对照机器可检 Oracle 判定是否通过",
                    ],
                    oracle=dict(chk.oracle),
                    playbook_id=pb.playbook_id,
                    requirement_ref="",
                    status="NOT_RUN",
                    diff_status="ADDED",
                    blocks_release=chk.severity in ("P0", "P1"),
                )
            )

    # 3. Historical open defect retest cases (if supplied from cross-version ledger)
    for hist in historical_retest_cases:
        cases.append(hist.model_copy(deep=True))

    coverage = _compute_coverage(points, cases)
    rev = EvalSuiteRevision(
        pack_slug=pack_slug,
        version_code=version_code,
        revision=1,
        title=title or f"{version_code} Rev 1 评测集",
        requirement_points=points,
        selected_playbooks=[pb.playbook_id for pb in active_playbooks],
        cases=cases,
        coverage=coverage,
        diff_summary={"UNCHANGED": 0, "MODIFIED": 0, "ADDED": len(cases), "DEPRECATED": 0},
        clarification_questions=clarifications,
        pack_rules_applied=applied_rules,
        source_doc_summary=dict(source_doc_summary or {}),
        generation_mode=generation_mode if llm_cases else "DETERMINISTIC_FALLBACK",
        model_used=model_used,
        degraded_reason="" if (llm_cases and generation_mode == "LLM_FIRST") else degraded_reason,
    )
    return _seal_revision(rev)


def diff_eval_revisions(
    previous: EvalSuiteRevision,
    new_requirements: str | Sequence[dict[str, Any] | RequirementPoint],
    *,
    changed_files: Sequence[str] = (),
    selected_playbooks: Sequence[str] | None = None,
    pack_business_rules: Sequence[dict[str, Any]] = (),
    source_doc_summary: dict[str, Any] | None = None,
) -> EvalSuiteRevision:
    """Compute same-version 3-way incremental diff (`Rev N -> Rev N+1`)."""
    new_points = parse_requirement_points(new_requirements)
    new_by_id = {p.point_id: p for p in new_points}
    prev_pts_by_id = {p.point_id: p for p in previous.requirement_points}
    prev_cases_by_req = {
        c.requirement_ref: c
        for c in previous.cases
        if c.requirement_ref and c.case_id == f"FUNC-{c.requirement_ref}"
    }
    prev_extra_llm_cases = [
        c
        for c in previous.cases
        if c.requirement_ref
        and c.case_id != f"FUNC-{c.requirement_ref}"
        and not c.playbook_id
        and not c.case_id.startswith(("FUNC-LIFE-", "FUNC-UI-", "FUNC-ADMIN-", "CROSS-"))
    ]
    prev_cases_by_id = {c.case_id: c for c in previous.cases}

    merged_cases: list[EvalCaseItem] = []

    # 1. Reconcile requirement-backed functional cases (3-way: UNCHANGED / MODIFIED / ADDED / DEPRECATED)
    for pt in new_points:
        prev_case = prev_cases_by_req.get(pt.point_id)
        pre, steps, new_oracle = _build_business_case_spec(pt, previous.pack_slug)
        if prev_case is None:
            merged_cases.append(
                EvalCaseItem(
                    case_id=f"FUNC-{pt.point_id}",
                    dimension="functional",
                    priority=pt.priority,
                    title=f"需求核验：{pt.text[:120]}",
                    preconditions=pre,
                    steps=steps,
                    oracle=new_oracle,
                    requirement_ref=pt.point_id,
                    status="NOT_RUN",
                    diff_status="ADDED",
                    blocks_release=pt.priority in ("P0", "P1"),
                )
            )
        elif (
            prev_case.oracle == new_oracle
            and prev_case.priority == pt.priority
            and (prev_pts_by_id.get(pt.point_id) is None or prev_pts_by_id[pt.point_id].text.strip() == pt.text.strip())
        ):
            # UNCHANGED: inherit previous PASS / MANUAL_PASS & evidence cleanly!
            inherited_status: CaseExecStatus = (
                prev_case.status if prev_case.status in ("PASS", "MANUAL_PASS") else prev_case.status
            )
            merged_cases.append(
                prev_case.model_copy(
                    update={
                        "diff_status": "UNCHANGED",
                        "status": inherited_status,
                        "previous_oracle": None,
                        "blocks_release": pt.priority in ("P0", "P1"),
                    }
                )
            )
        else:
            # MODIFIED: preserve old oracle for diff display & force STALE_NEED_RETEST!
            merged_cases.append(
                prev_case.model_copy(
                    update={
                        "priority": pt.priority,
                        "title": f"需求核验：{pt.text[:120]}",
                        "oracle": new_oracle,
                        "previous_oracle": dict(prev_case.oracle),
                        "diff_status": "MODIFIED",
                        "status": "STALE_NEED_RETEST",
                        "inherited_evidence": None,
                        "blocks_release": pt.priority in ("P0", "P1"),
                    }
                )
            )

    # Deprecated requirements (present in Rev N, absent in Rev N+1) -> archived & non-blocking
    for req_id, prev_case in prev_cases_by_req.items():
        if req_id not in new_by_id:
            merged_cases.append(
                prev_case.model_copy(
                    update={
                        "diff_status": "DEPRECATED",
                        "status": "DEPRECATED",
                        "blocks_release": False,
                    }
                )
            )

    # Preserve custom LLM-generated requirement cases across incremental diffs
    for extra_c in prev_extra_llm_cases:
        if extra_c.requirement_ref not in new_by_id:
            merged_cases.append(
                extra_c.model_copy(update={"diff_status": "DEPRECATED", "status": "DEPRECATED", "blocks_release": False})
            )
        else:
            prev_pt = prev_pts_by_id.get(extra_c.requirement_ref)
            cur_pt = new_by_id[extra_c.requirement_ref]
            text_changed = prev_pt is not None and prev_pt.text.strip() != cur_pt.text.strip()
            merged_cases.append(
                extra_c.model_copy(
                    update={
                        "diff_status": "MODIFIED" if text_changed else "UNCHANGED",
                        "status": "STALE_NEED_RETEST" if (text_changed and extra_c.status in ("PASS", "MANUAL_PASS")) else extra_c.status,
                    }
                )
            )

    # 1.5 Reconcile Senior QA atomic lifecycle, UI, admin-console & pack cross-collision cases
    depth_cases = build_atomic_lifecycle_and_admin_cases(new_points, previous.pack_slug, EvalCaseItem)
    cross_cases, applied_rules = build_pack_cross_collision_cases(new_points, pack_business_rules, previous.pack_slug, EvalCaseItem)
    for exp_case in (*depth_cases, *cross_cases):
        prev_exp = prev_cases_by_id.get(exp_case.case_id)
        if prev_exp is not None and prev_exp.oracle == exp_case.oracle:
            merged_cases.append(
                prev_exp.model_copy(update={"diff_status": "UNCHANGED", "previous_oracle": None})
            )
        else:
            merged_cases.append(exp_case)
    clarifications = build_clarification_questions(
        new_points,
        pack_rules=pack_business_rules,
        source_doc_summary=source_doc_summary or previous.source_doc_summary,
    )

    # 2. Reconcile playbook cases
    eff_playbooks = list(selected_playbooks) if selected_playbooks is not None else list(previous.selected_playbooks)
    if changed_files:
        for m in match_adversarial_playbooks(" ".join(changed_files), changed_files=changed_files, include_unmatched=False):
            if m.matched_score > 0 and m.playbook.playbook_id not in eff_playbooks:
                eff_playbooks.append(m.playbook.playbook_id)

    all_matched = {m.playbook.playbook_id: m.playbook for m in match_adversarial_playbooks("", include_unmatched=True)}
    active_pb_case_ids: set[str] = set()
    for pb_id in eff_playbooks:
        pb = all_matched.get(pb_id)
        if pb is None:
            continue
        for chk in pb.checks:
            cid = f"PB-{chk.check_id}"
            active_pb_case_ids.add(cid)
            prev_pb = prev_cases_by_id.get(cid)
            if prev_pb is not None:
                merged_cases.append(
                    prev_pb.model_copy(
                        update={
                            "diff_status": "UNCHANGED",
                            "previous_oracle": None,
                        }
                    )
                )
            else:
                merged_cases.append(
                    EvalCaseItem(
                        case_id=cid,
                        dimension=pb.category,
                        priority=chk.severity,
                        title=chk.title,
                        preconditions=f"启用对抗模式库：{pb.title}",
                        steps=[
                            f"构造对抗测试上下文（{pb.playbook_id}/{chk.check_id}）",
                            "执行探测并核验机器可检 Oracle",
                        ],
                        oracle=dict(chk.oracle),
                        playbook_id=pb.playbook_id,
                        status="NOT_RUN",
                        diff_status="ADDED",
                        blocks_release=chk.severity in ("P0", "P1"),
                    )
                )

    for prev_case in previous.cases:
        if prev_case.playbook_id and prev_case.case_id not in active_pb_case_ids:
            merged_cases.append(
                prev_case.model_copy(
                    update={"diff_status": "DEPRECATED", "status": "DEPRECATED", "blocks_release": False}
                )
            )

    counts = {"UNCHANGED": 0, "MODIFIED": 0, "ADDED": 0, "DEPRECATED": 0}
    for c in merged_cases:
        counts[c.diff_status] = counts.get(c.diff_status, 0) + 1

    rev_next = EvalSuiteRevision(
        pack_slug=previous.pack_slug,
        version_code=previous.version_code,
        revision=previous.revision + 1,
        title=f"{previous.version_code} Rev {previous.revision + 1} 增量修订评测集",
        requirement_points=new_points,
        selected_playbooks=eff_playbooks,
        cases=merged_cases,
        coverage=_compute_coverage(new_points, merged_cases),
        diff_summary=counts,
        review_status="DRAFT",
        clarification_questions=clarifications,
        pack_rules_applied=applied_rules or list(previous.pack_rules_applied),
        source_doc_summary=dict(source_doc_summary or previous.source_doc_summary),
        rounds_summary=list(previous.rounds_summary),
    )
    return _seal_revision(rev_next)


def select_execution_scope(
    revision: EvalSuiteRevision,
    *,
    mode: Literal["incremental", "full"] = "incremental",
) -> dict[str, Any]:
    """Select cases to run for 'incremental' (changed+added+stale) vs 'full' (all non-deprecated)."""
    if mode == "full":
        selected = [c for c in revision.cases if c.diff_status != "DEPRECATED"]
        skipped_inherited: list[str] = []
    else:
        selected = [
            c
            for c in revision.cases
            if c.diff_status != "DEPRECATED" and c.status not in ("PASS", "MANUAL_PASS", "DEPRECATED")
        ]
        skipped_inherited = [
            c.case_id
            for c in revision.cases
            if c.diff_status != "DEPRECATED" and c.status in ("PASS", "MANUAL_PASS")
        ]
    deprecated = [c.case_id for c in revision.cases if c.diff_status == "DEPRECATED"]
    return {
        "mode": mode,
        "revision": revision.revision,
        "selected_count": len(selected),
        "reused_pass_count": len(skipped_inherited),
        "selected_case_ids": [c.case_id for c in selected],
        "inherited_pass_skipped_ids": skipped_inherited,
        "deprecated_archived_ids": deprecated,
    }
