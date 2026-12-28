"""7 Generic Senior QA Adversarial Playbooks (100% project-agnostic, zero business hardcoding).

Automatically matches and injects checkable attack surfaces into any requirement/version eval suite:
1. `security_baseline` — Auth 401/403, IDOR, CSRF, login anti-enumeration, Cookie flags, HSTS/CSP/Retry-After, 422 stacktrace leak
2. `concurrency_consistency` — ETag / version / revision optimistic lock detection
3. `i18n_rtl_unicode` — Locale consistency, Arabic RTL, 320px narrow viewport overflow, Unicode NFC/NFD equivalence
4. `input_boundary_idempotency` — Max length truncation, whitespace block, XSS escape, double-click dedup, unbreakable word wrap
5. `session_isolation_resilience` — Multi-tab logout & Back anti-leak, multi-role draft isolation, single-page offline recovery
6. `visual_media_above_fold` — Above-the-fold images 100% loaded, lazy offscreen exemption, occlusion detection
7. `controlled_rate_limit` — Graduated ramp stopping immediately on first 429 (forbids real production accounts)
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

PlaybookCategory = Literal[
    "security",
    "concurrency",
    "i18n",
    "input_boundary",
    "resilience",
    "media",
    "rate_limit",
    "lifecycle_ui",
]


class AdversarialCheckSpec(BaseModel):
    check_id: str
    title: str
    oracle: dict[str, Any] = Field(default_factory=dict)
    severity: Literal["P0", "P1", "P2"] = "P1"


class AdversarialPlaybook(BaseModel):
    playbook_id: str
    title: str
    category: PlaybookCategory
    severity: Literal["P0", "P1", "P2"] = "P1"
    description: str
    default_enabled: bool = True
    requires_canary_only_in_prod: bool = False
    match_keywords: list[str] = Field(default_factory=list)
    checks: list[AdversarialCheckSpec] = Field(default_factory=list)


class MatchedPlaybook(BaseModel):
    playbook: AdversarialPlaybook
    matched_score: int = 0
    matched_reasons: list[str] = Field(default_factory=list)
    recommended: bool = True


_PLAYBOOKS: tuple[AdversarialPlaybook, ...] = (
    AdversarialPlaybook(
        playbook_id="security_baseline",
        title="安全基线 Playbook（鉴权 / 越权 / 响应头 / 防泄露）",
        category="security",
        severity="P0",
        description="核验未登录 401/403、越权直连拦截、CSRF、登录防枚举、Cookie 安全属性、HSTS/CSP/Retry-After 响应头及 422 畸形体防栈泄露。",
        default_enabled=True,
        match_keywords=[
            "auth", "login", "token", "cookie", "csrf", "rbac", "permission", "admin", "api", "pay",
            "登录", "权限", "越权", "安全", "接口", "鉴权", "角色", "配置",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="SEC-01",
                title="未登录访问受保护接口返回 401/403 且无敏感体泄露",
                oracle={"status_in": [401, 403], "no_stacktrace": True},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="SEC-02",
                title="越权直连（IDOR）与缺失 CSRF Token 必须被拦截",
                oracle={"status_in": [401, 403, 404], "cross_tenant_blocked": True},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="SEC-03",
                title="登录防枚举（错误账号与错误密码提示结构一致）",
                oracle={"anti_enumeration_consistent": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="SEC-04",
                title="Cookie 安全属性（HttpOnly/SameSite/Secure）与 HSTS/CSP 响应头核查",
                oracle={"cookie_flags": ["HttpOnly", "SameSite"], "headers_checked": ["Strict-Transport-Security", "Content-Security-Policy"]},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="SEC-05",
                title="422 畸形 JSON 报错体禁止泄露内部堆栈与文件路径",
                oracle={"status_in": [400, 422], "no_internal_trace_leak": True},
                severity="P1",
            ),
        ],
    ),
    AdversarialPlaybook(
        playbook_id="concurrency_consistency",
        title="并发一致性 Playbook（ETag / 乐观锁防静默覆盖）",
        category="concurrency",
        severity="P1",
        description="检查关键配置与列表编辑接口是否返回 ETag / version / revision 乐观锁机制，识别双人并发编辑静默覆盖风险。",
        default_enabled=True,
        match_keywords=[
            "config", "setting", "edit", "update", "save", "concurrent", "lock", "etag", "order", "ticket",
            "配置", "编辑", "保存", "并发", "覆盖", "更新", "审批", "状态",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="CONC-01",
                title="关键写资源返回 ETag / version / revision 乐观锁标识",
                oracle={"optimistic_lock_present": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="CONC-02",
                title="过期版本并发写返回 409/412 而非静默覆盖",
                oracle={"stale_write_status_in": [409, 412]},
                severity="P1",
            ),
        ],
    ),
    AdversarialPlaybook(
        playbook_id="i18n_rtl_unicode",
        title="多语言 / RTL / Unicode Playbook",
        category="i18n",
        severity="P1",
        description="核验语言清单前后端一致性、阿拉伯语 RTL 布局、320px 极窄屏零水平溢出及 Unicode NFC/NFD 等价字符与跨语兜底。",
        default_enabled=True,
        match_keywords=[
            "i18n", "locale", "lang", "rtl", "arabic", "ar", "unicode", "mobile", "h5", "responsive",
            "多语言", "国际化", "翻译", "阿拉伯语", "窄屏", "移动端", "字符",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="I18N-01",
                title="前后端语言清单一致且支持跨语兜底（无裸 key 泄露）",
                oracle={"locale_inventory_match": True, "no_raw_i18n_keys": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="I18N-02",
                title="阿拉伯语 RTL 布局（dir=rtl）与 320px 极窄屏零水平溢出",
                oracle={"rtl_dir": "rtl", "scrollWidth_lte_viewport_320": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="I18N-03",
                title="Unicode NFC/NFD 等价字符搜索与保存一致性",
                oracle={"unicode_nfc_nfd_equivalent": True},
                severity="P2",
            ),
        ],
    ),
    AdversarialPlaybook(
        playbook_id="input_boundary_idempotency",
        title="输入边界与防重 Playbook",
        category="input_boundary",
        severity="P1",
        description="核验超长文本截断计数提示、空/纯空白禁发、XSS 实体转义、快速双击防重复提交、无空格长字符串换行不撑破容器。",
        default_enabled=True,
        match_keywords=[
            "input", "form", "chat", "comment", "message", "search", "submit", "xss", "editor",
            "输入", "表单", "消息", "评论", "提交", "搜索", "草稿", "文本框",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="INP-01",
                title="空/纯空白输入禁止提交，超长文本显示准确截断计数",
                oracle={"whitespace_blocked": True, "max_length_enforced": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="INP-02",
                title="XSS 载荷实体转义（零脚本执行）且无空格长串自动换行",
                oracle={"xss_escaped": True, "long_token_wrapped": True},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="INP-03",
                title="快速双击防重复提交（幂等锁或按钮禁用）",
                oracle={"duplicate_submit_prevented": True},
                severity="P1",
            ),
        ],
    ),
    AdversarialPlaybook(
        playbook_id="session_isolation_resilience",
        title="会话隔离与状态韧性 Playbook",
        category="resilience",
        severity="P0",
        description="核验多标签页退出后旧页签自动跳转与浏览器后退防泄露、多角色切换草稿零串号、单页断网与重连恢复。",
        default_enabled=True,
        match_keywords=[
            "session", "logout", "switch", "account", "tab", "offline", "ws", "websocket", "reconnect", "support", "chat",
            "会话", "退出", "切换账号", "隔离", "串号", "草稿", "断网", "离线", "重连", "客服",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="ISO-01",
                title="多标签页退出后旧页签自动跳转登录且浏览器后退不泄露受保护内容",
                oracle={"multi_tab_logout_redirect": True, "back_button_no_leak": True},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="ISO-02",
                title="多角色/多账号切换草稿隔离与零串号",
                oracle={"cross_account_contamination": 0},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="ISO-03",
                title="单页断网友好提示且网络恢复后自动重连同步",
                oracle={"offline_banner_visible": True, "reconnect_recovered": True},
                severity="P1",
            ),
        ],
    ),
    AdversarialPlaybook(
        playbook_id="visual_media_above_fold",
        title="首屏视觉与媒体 Playbook",
        category="media",
        severity="P1",
        description="核验视口内首屏可见图片 100% 加载成功、屏外懒加载图片豁免、关键按钮与内容零遮挡。",
        default_enabled=True,
        match_keywords=[
            "image", "img", "banner", "card", "feed", "news", "media", "video", "ui", "layout", "home",
            "图片", "首屏", "视觉", "媒体", "懒加载", "遮挡", "卡片", "首页", "列表",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="MED-01",
                title="首屏视口内可见图片加载成功率 100%（屏外 loading=lazy 豁免）",
                oracle={"above_fold_loaded_ratio": 1.0, "offscreen_lazy_exempt": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="MED-02",
                title="核心交互控件零元素遮挡（elementFromPoint 命中）",
                oracle={"critical_occlusion_count": 0},
                severity="P1",
            ),
        ],
    ),
    AdversarialPlaybook(
        playbook_id="controlled_rate_limit",
        title="受控限流边界探测 Playbook（遇首个 429 立即停手）",
        category="rate_limit",
        severity="P1",
        description="按梯度递增请求目标接口，遇到首个 HTTP/WS 429 立即停止并记录精确窗口计数、Request-ID 与 Retry-After 响应头；严禁使用真实线上账号。",
        default_enabled=False,
        requires_canary_only_in_prod=True,
        match_keywords=[
            "rate", "limit", "429", "throttle", "burst", "quota", "send", "ws", "login", "sms", "otp",
            "限流", "限频", "并发", "压测", "防刷", "频率", "窗口",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="RL-01",
                title="梯度探测遇到首个 429 立即停手并记录窗口计数 / Request-ID / Retry-After",
                oracle={"stop_on_first_429": True, "retry_after_header_present": True, "canary_only_in_prod": True},
                severity="P1",
            ),
        ],
    ),
    AdversarialPlaybook(
        playbook_id="entitlement_lifecycle_ui",
        title="权益生命周期与前端展示状态 Playbook（生效 / 过期 / 显示 / 切号）",
        category="lifecycle_ui",
        severity="P0",
        description="针对会员、VIP、订阅、套餐与权益类需求，系统化覆盖未开通防越权、生效态持久化、过期临界自动降级、续费重激活、前端多位置显示一致性及切号防残留。",
        default_enabled=True,
        match_keywords=[
            "vip", "member", "membership", "subscription", "subscribe", "entitlement", "plan", "tier", "coupon", "expire",
            "会员", "权益", "订阅", "套餐", "特权", "过期", "到期", "续费", "宽限期", "降级", "徽章", "角标", "卡券",
        ],
        checks=[
            AdversarialCheckSpec(
                check_id="LIFE-01",
                title="未开通 / 游客态展示锁态与开通引导，后端直调特权接口返回 401/403",
                oracle={"verifiability": "browser_or_manual", "unsubscribed_blocked": True},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="LIFE-02",
                title="权益生效态即时生效，F5 刷新、重登与 PC/H5 切端后状态持久一致",
                oracle={"verifiability": "browser_or_manual", "active_persisted": True},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="LIFE-03",
                title="权益过期临界点自动降级，前端缓存特权即时撤销且后端拒绝过期凭证",
                oracle={"verifiability": "browser_or_manual", "expired_downgraded": True},
                severity="P0",
            ),
            AdversarialCheckSpec(
                check_id="LIFE-04",
                title="生效中续费有效期正确顺延累加，过期后重新激活即时恢复且不重复扣费",
                oracle={"verifiability": "browser_or_manual", "renewal_state_consistent": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="LIFE-05",
                title="前端多位置显示状态一致（头像/导航栏徽章、权益页三态卡片、业务页特权标识、PC/H5）",
                oracle={"verifiability": "browser_or_manual", "frontend_display_consistent": True},
                severity="P1",
            ),
            AdversarialCheckSpec(
                check_id="LIFE-06",
                title="特权账号退出切换普通/游客账号后，前端徽章与本地特权缓存 100% 清零无残留",
                oracle={"verifiability": "browser_or_manual", "account_switch_zero_residue": True},
                severity="P0",
            ),
        ],
    ),
)

_STACKTRACE_RE = re.compile(
    r"(Traceback \(most recent call last\)|File \"[^\"]+\.py\"|at Object\.|NullPointerException|SQLSTATE\[|sqlalchemy\.exc)",
    re.IGNORECASE,
)


def list_all_playbooks() -> list[AdversarialPlaybook]:
    return [p.model_copy(deep=True) for p in _PLAYBOOKS]


def get_playbook(playbook_id: str) -> AdversarialPlaybook | None:
    for p in _PLAYBOOKS:
        if p.playbook_id == playbook_id:
            return p.model_copy(deep=True)
    return None


def match_adversarial_playbooks(
    instruction: str,
    *,
    changed_files: Sequence[str] = (),
    include_unmatched: bool = True,
) -> list[MatchedPlaybook]:
    """Match and rank the 7 adversarial playbooks against an NL requirement and/or changed files."""
    haystack = " ".join([instruction or "", *changed_files]).lower()
    matched: list[MatchedPlaybook] = []
    for pb in _PLAYBOOKS:
        hits = [kw for kw in pb.match_keywords if kw.lower() in haystack]
        score = len(hits)
        reasons = [f"命中关键词: {', '.join(hits[:5])}"] if hits else (
            ["默认资深测试基线推荐"] if pb.default_enabled else ["按需勾选（高影响/受控限流专项）"]
        )
        recommended = score > 0 or pb.default_enabled
        if include_unmatched or recommended:
            matched.append(
                MatchedPlaybook(
                    playbook=pb.model_copy(deep=True),
                    matched_score=score,
                    matched_reasons=reasons,
                    recommended=recommended,
                )
            )
    matched.sort(key=lambda m: (-m.matched_score, not m.recommended, m.playbook.playbook_id))
    return matched


# ── Deterministic Playbook Evaluators ───────────────────────────────────────


def evaluate_security_response(
    *,
    status_code: int,
    headers: dict[str, str],
    body_text: str = "",
    set_cookie_headers: Sequence[str] = (),
    is_https: bool = True,
) -> dict[str, Any]:
    """Audit security headers, cookie flags, and 422/5xx stacktrace leak."""
    low_headers = {k.lower(): v for k, v in (headers or {}).items()}
    findings: list[str] = []

    if is_https and "strict-transport-security" not in low_headers:
        findings.append("MISSING_HEADER: Strict-Transport-Security (HSTS)")
    if "content-security-policy" not in low_headers:
        findings.append("MISSING_HEADER: Content-Security-Policy (CSP)")
    if status_code == 429 and "retry-after" not in low_headers:
        findings.append("MISSING_HEADER: Retry-After on HTTP 429")

    for cookie in set_cookie_headers:
        low_c = cookie.lower()
        if "httponly" not in low_c:
            findings.append("INSECURE_COOKIE: missing HttpOnly")
        if "samesite" not in low_c:
            findings.append("INSECURE_COOKIE: missing SameSite")
        if is_https and "secure" not in low_c:
            findings.append("INSECURE_COOKIE: missing Secure over HTTPS")

    if status_code >= 400 and _STACKTRACE_RE.search(body_text or ""):
        findings.append("STACKTRACE_LEAK: internal error trace exposed in HTTP error body")

    return {
        "ok": not findings,
        "status_code": status_code,
        "findings": findings,
        "present_headers": sorted(
            h for h in ("strict-transport-security", "content-security-policy", "retry-after", "etag", "cache-control")
            if h in low_headers
        ),
    }


def evaluate_optimistic_lock(
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check whether a config/entity API exposes ETag/version/revision optimistic locking."""
    low_headers = {k.lower(): v for k, v in (headers or {}).items()}
    has_etag = bool(low_headers.get("etag"))
    body = json_body if isinstance(json_body, dict) else {}
    nested = body.get("data")
    data = nested if isinstance(nested, dict) else body
    version_keys = [k for k in ("version", "revision", "etag", "lock_version", "row_version") if k in data]
    ok = has_etag or bool(version_keys)
    return {
        "ok": ok,
        "has_etag": has_etag,
        "version_fields": version_keys,
        "risk": "" if ok else "SILENT_OVERWRITE_RISK: endpoint lacks ETag / version / revision optimistic lock",
    }


def evaluate_unicode_nfc_nfd(text_nfc_result: str, text_nfd_result: str) -> dict[str, Any]:
    """Verify NFC and NFD canonically equivalent strings produce equivalent results."""
    a = unicodedata.normalize("NFC", text_nfc_result or "")
    b = unicodedata.normalize("NFC", text_nfd_result or "")
    return {"ok": a == b, "nfc_normalized": a, "nfd_normalized": b}


def run_controlled_rate_limit_probe(
    send_request: Callable[[int], dict[str, Any]],
    *,
    max_requests: int = 30,
    is_production: bool = False,
    actor_canary_owned: bool = False,
) -> dict[str, Any]:
    """Graduated rate-limit probe that IMMEDIATELY stops on first 429 and forbids real prod accounts."""
    if is_production and not actor_canary_owned:
        raise PermissionError(
            "RATE_LIMIT_PROD_REAL_ACCOUNT_FORBIDDEN: production rate-limit probing requires canary_owned=true actor"
        )
    bounded = max(1, min(int(max_requests), 100))
    sent = 0
    first_429_at: int | None = None
    request_id = ""
    retry_after = ""
    status_counts: dict[str, int] = {}

    for seq in range(1, bounded + 1):
        resp = send_request(seq)
        sent = seq
        code = int(resp.get("status_code") or 0)
        status_counts[str(code)] = status_counts.get(str(code), 0) + 1
        hdrs = {k.lower(): str(v) for k, v in (resp.get("headers") or {}).items()}
        if code == 429 or resp.get("ws_rate_limited") is True:
            first_429_at = seq
            request_id = hdrs.get("x-request-id") or hdrs.get("request-id") or str(resp.get("request_id") or "")
            retry_after = hdrs.get("retry-after") or ""
            break  # Hard stop immediately on first 429!

    return {
        "requests_sent": sent,
        "max_requests": bounded,
        "hit_429": first_429_at is not None,
        "first_429_window_count": first_429_at,
        "stopped_immediately_on_429": first_429_at is not None and sent == first_429_at,
        "request_id": request_id,
        "retry_after": retry_after,
        "status_distribution": status_counts,
    }
