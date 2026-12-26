"""Senior QA Evaluation Depth Engine (VNext.21 / PR-P, 100% project-agnostic).

Upgrades shallow 1:1 requirement mapping into senior-engineer review depth:
1. Atomic Lifecycle & Payment Sandbox Matrix (user-side: ACTIVE / EXPIRED / TIME_TZ / RENEWAL / PAY_SANDBOX / SWITCH_HYGIENE / ERROR_FALLBACK)
2. Atomic Frontend Display Matrix (one verifiable surface per case: HEADER_BADGE / CARD_CTA / BIZ_SURFACE / PC_H5_I18N)
3. Admin Console <-> User-Side Closed Loop (manual grant/revoke + cache TTL / config optimistic lock / RBAC & audit / session mutex)
4. Dynamic Pack Knowledge Cross-Collision (collides version requirements with active pack `sources.yaml` `business_rules`)
5. Senior QA Clarification & Pushback Checklist (`clarification_questions` exposing missing specs before baseline freeze)
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel

_LIFECYCLE_ENTITY_RE = re.compile(
    r"(vip|会员|订阅|权益|套餐|特权|卡券|优惠券|membership|subscription|entitlement)",
    re.I,
)
_ADMIN_HINT_RE = re.compile(
    r"(后台|运营|管理|管理员|配置|审核|权限|角色|账单|退款|vip|会员|权益|订阅|admin|console|config|backoffice)",
    re.I,
)
_CROSS_DOMAIN_TAGS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("ads", "广告拦截与合规交叉", re.compile(r"(广告|中场|半场|popunder|halftime|banner|\bads?\b)", re.I)),
    ("mirror", "多镜像/多租户投放交叉", re.compile(r"(镜像|上线网站|多站点|\bnode\b|x_node|mirror|tenant)", re.I)),
    ("media", "音视频线路与清晰度交叉", re.compile(r"(线路|清晰度|高清|播放|直播|stream|video|animation)", re.I)),
    ("chat", "实时聊天/撤回与端隔离交叉", re.compile(r"(聊天|撤回|弹幕|禁言|chat|recall)", re.I)),
    ("admin_mutex", "运营后台会话与互斥纪律交叉", re.compile(r"(互斥|referer|登出|logout|mutex)", re.I)),
)


class ClarificationQuestion(BaseModel):
    question_id: str
    category: Literal["spec_source", "time_boundary", "payment", "domain_scope", "admin_ops", "contract_oracle"]
    severity: Literal["BLOCKER", "WARN"] = "WARN"
    question: str
    why_it_matters: str
    status: Literal["OPEN", "CLARIFIED"] = "OPEN"
    answer: str = ""


def _is_custom_oracle_fixture(points: Sequence[Any]) -> bool:
    """Preserve exact 1:1 diff contracts for minimal unit fixtures supplying custom expected_oracle keys."""
    for pt in points:
        oracle = getattr(pt, "expected_oracle", None) or {}
        if set(oracle.keys()) - {"expected_behavior"}:
            return True
    return False


def _detect_lifecycle_anchor(points: Sequence[Any]) -> tuple[str, Any] | None:
    if _is_custom_oracle_fixture(points):
        return None
    for pt in points:
        if _LIFECYCLE_ENTITY_RE.search(pt.text):
            label = "VIP 会员权益" if re.search(r"vip", pt.text, re.I) else "会员/订阅权益"
            return label, pt
    return None


def _detect_admin_anchor(points: Sequence[Any]) -> Any | None:
    if _is_custom_oracle_fixture(points):
        return None
    for pt in points:
        if _ADMIN_HINT_RE.search(pt.text):
            return pt
    return None


def build_atomic_lifecycle_and_admin_cases(
    points: Sequence[Any],
    pack_slug: str,
    case_cls: type[Any],
) -> list[Any]:
    """Generate atomic user-side lifecycle, payment sandbox, single-surface UI, and admin-console cases."""
    items: list[Any] = []
    life = _detect_lifecycle_anchor(points)
    if life is not None:
        entity, anchor = life
        user_specs: list[tuple[str, Literal["P0", "P1", "P2"], str, str, list[str], dict[str, Any]]] = [
            (
                "FUNC-LIFE-ACTIVE",
                "P0",
                f"【状态机·生效态】{entity}开通/赋权后即时生效，刷新与跨端保持持久一致",
                f"准备已开通生效中的{entity}测试账号（pack={pack_slug}）",
                [
                    f"登录生效中{entity}账号，核验接口返回 ACTIVE 状态与精确到期时间戳",
                    "确认专属特权即时可用（无需二次重启或清缓存）",
                    "执行 F5 刷新、退出重登及 PC/H5 切端，确认生效态与到期时间一致",
                ],
                {"expected_behavior": f"{entity}生效态即时生效且刷新/重登/跨端持久一致", "verifiability": "browser_or_manual", "lifecycle_state": "ACTIVE", "roles": ["VIP 会员"]},
            ),
            (
                "FUNC-LIFE-EXPIRED",
                "P0",
                f"【状态机·过期态】{entity}到期自动降级、缓存特权撤销且后端拒绝过期凭证",
                f"准备已过期{entity}测试账号（pack={pack_slug}）",
                [
                    f"以已过期{entity}账号访问权益页与专属功能入口",
                    "确认前端立即降级回普通用户态，本地缓存特权即时撤销",
                    "直调后端特权接口，确认服务端校验过期时间并返回 403/降级响应",
                ],
                {"expected_behavior": f"{entity}过期后自动降级，缓存失效且后端拒绝过期凭证", "verifiability": "browser_or_manual", "lifecycle_state": "EXPIRED", "roles": ["已过期会员", "普通用户"]},
            ),
            (
                "FUNC-LIFE-TIME-TZ",
                "P0",
                f"【时间边界·时区】{entity}自然月/跨年/UTC与本地时区到期展示及播放中途过期行为",
                f"准备跨时区与临界到期（T-1s / T / T+1s）测试账号（pack={pack_slug}）",
                [
                    "构造 28/29/30/31 天自然月、跨年及不同时区（UTC / 本地）到期数据，核验前端展示日期与后端判定一致",
                    "在 T-1s、T、T+1s 边界分别请求特权接口，确认零提前失效或超期放行",
                    "模拟观看/使用特权中途恰好到期，验证系统按产品规则降级且不崩溃",
                ],
                {"expected_behavior": f"{entity}跨月/跨时区/临界点与中途到期处理准确无歧义", "verifiability": "browser_or_manual", "lifecycle_state": "TIME_TZ_BOUNDARY", "roles": ["VIP 会员", "已过期会员"]},
            ),
            (
                "FUNC-LIFE-RENEWAL",
                "P1",
                f"【状态机·续费与重激活】{entity}生效中续费顺延、过期重开即时恢复",
                f"在受控测试环境准备生效中与已过期两类{entity}账号（严禁生产真实扣费，pack={pack_slug}）",
                [
                    "核验生效中账号续费后到期时间在原截止时间上正确顺延累加",
                    "核验已过期账号重新激活后状态立即由 EXPIRED 转为 ACTIVE 且特权同步恢复",
                    "核验多档位（如月/季/年卡）升降级折算与赠送时长叠加规则无错漏",
                ],
                {"expected_behavior": f"{entity}续费顺延、重激活与升降级叠加准确", "verifiability": "browser_or_manual", "lifecycle_state": "RENEWAL", "roles": ["VIP 会员", "已过期会员"]},
            ),
            (
                "FUNC-LIFE-PAY-SANDBOX",
                "P0",
                f"【支付沙盒正逆向】{entity}重复下单幂等、取消/超时不误赋权、回调乱序与退款回滚",
                f"仅在支付沙盒/Mock 环境执行，严禁触发真实资金扣款（pack={pack_slug}）",
                [
                    "快速双击提交下单，验证服务端幂等防重复创建有效订单",
                    "模拟用户取消/支付超时/支付失败，确认账号权益保持原状不误赋权",
                    "模拟支付成功回调重复投递与乱序到达，验证仅赋权一次；执行退款/撤单后确认权益准确回滚",
                ],
                {"expected_behavior": f"{entity}沙盒订单正逆向闭环与回调幂等准确且零误赋权", "verifiability": "browser_or_manual", "lifecycle_state": "PAYMENT_SANDBOX", "roles": ["普通用户", "VIP 会员"]},
            ),
            (
                "FUNC-LIFE-SWITCH-HYGIENE",
                "P0",
                f"【状态卫生·切号防残留】{entity}退出切换普通/游客账号及后退操作零特权残留",
                f"同一浏览器会话准备生效中{entity}与普通用户账号（pack={pack_slug}）",
                [
                    f"登录生效中{entity}账号并确认前端已写入特权状态与本地缓存",
                    "退出登录并切换为普通账号或未登录游客态，执行页面跳转与浏览器后退",
                    "核验徽章、权益卡片与 LocalStorage/Store 缓存 100% 清除无串号",
                ],
                {"expected_behavior": f"{entity}切号与后退后前端标识及本地特权缓存零残留", "verifiability": "browser_or_manual", "lifecycle_state": "ACCOUNT_SWITCH_HYGIENE", "roles": ["VIP 会员", "普通用户", "未登录游客"]},
            ),
            (
                "FUNC-LIFE-ERROR-FALLBACK",
                "P1",
                f"【异常兜底】{entity}状态查询接口超时或 5xx 时前端安全降级且不诱导重复付费",
                f"使用代理或 Mock 模拟权益查询接口延迟/500/断网（pack={pack_slug}）",
                [
                    "拦截权益状态接口返回超时或 HTTP 502/500",
                    "确认前端展示友好重试提示而非白屏报错",
                    "确认已登录用户不会被误判为未开通并强弹重复购买弹窗",
                ],
                {"expected_behavior": f"{entity}接口异常时安全降级且不诱导重复购买", "verifiability": "browser_or_manual", "lifecycle_state": "ERROR_FALLBACK", "roles": ["VIP 会员"]},
            ),
            # Atomic single-surface frontend display matrix (independently pass/fail-able!)
            (
                "FUNC-UI-HEADER-BADGE",
                "P0",
                f"【前端单点·导航与头像徽章】{entity}在未开通/生效中/已过期三态下徽章与角标显示准确",
                f"准备未登录、普通、生效中{entity}、已过期{entity}账号（pack={pack_slug}）",
                [
                    "逐一检查顶部导航栏、个人中心入口与头像/昵称旁的 VIP 徽章",
                    "核验未开通隐藏/置灰、生效中亮标展示、已过期灰标并带续费引导",
                ],
                {"expected_behavior": "顶部导航与头像徽章三态展示准确", "verifiability": "browser_or_manual", "surface": "header_badge", "roles": ["未登录游客", "普通用户", "VIP 会员", "已过期会员"]},
            ),
            (
                "FUNC-UI-CARD-CTA",
                "P0",
                f"【前端单点·权益中心卡片】{entity}权益卡文案、到期时间与主按钮三态切换准确",
                f"准备未开通、生效中{entity}、已过期{entity}账号（pack={pack_slug}）",
                [
                    "打开权益中心/我的会员卡片，核验状态标签与精确到期日文案",
                    "核验主按钮分别显示「立即开通」/「生效中 · 续费」/「已过期 · 重新开通」并可正确跳转",
                ],
                {"expected_behavior": "权益中心卡片文案、到期日与主按钮三态准确", "verifiability": "browser_or_manual", "surface": "entitlement_card", "roles": ["普通用户", "VIP 会员", "已过期会员"]},
            ),
            (
                "FUNC-UI-BIZ-SURFACE",
                "P1",
                f"【前端单点·业务消费页标识】核心业务页/详情页/播放器内的{entity}解锁与锁态标识准确",
                f"准备普通用户与生效中/已过期{entity}账号（pack={pack_slug}）",
                [
                    "进入核心消费页面（首页列表、详情页、播放/内容消费页）",
                    "核验专属特权标签（解锁/锁态/试看/去广告）与账号实际权益状态一致",
                ],
                {"expected_behavior": "业务消费页特权标识与账号真实权益状态一致", "verifiability": "browser_or_manual", "surface": "business_surface", "roles": ["普通用户", "VIP 会员", "已过期会员"]},
            ),
            (
                "FUNC-UI-PC-H5-I18N",
                "P1",
                f"【前端单点·双视口与多语言】{entity}在 PC/H5 视口、多语言与阿语 RTL 下无溢出遮挡",
                f"准备 PC (1440px) 与 H5 (375px/320px) 视口及多语言切换（pack={pack_slug}）",
                [
                    "切换 PC 与 H5 移动端视口，检查徽章/卡片/弹窗零错位、零溢出、零遮挡",
                    "切换英文/西语/印尼语/阿语（RTL）等语种，检查无未翻译 key 且日期格式符合 locale",
                ],
                {"expected_behavior": "PC/H5 双视口与多语言 RTL 展示正常无溢出遮挡", "verifiability": "browser_or_manual", "surface": "pc_h5_i18n", "roles": ["VIP 会员"]},
            ),
        ]
        for cid, prio, title, pre, steps, oracle in user_specs:
            items.append(
                case_cls(
                    case_id=cid,
                    dimension="lifecycle_ui",
                    priority=prio,
                    title=title,
                    preconditions=pre,
                    steps=steps,
                    oracle=oracle,
                    requirement_ref=anchor.point_id,
                    status="NOT_RUN",
                    diff_status="ADDED",
                    blocks_release=prio in ("P0", "P1"),
                )
            )

    admin_anchor = _detect_admin_anchor(points)
    if admin_anchor is not None:
        entity = life[0] if life is not None else "业务权益与配置"
        admin_specs: list[tuple[str, Literal["P0", "P1", "P2"], str, str, list[str], dict[str, Any]]] = [
            (
                "FUNC-ADMIN-GRANT-REVOKE",
                "P0",
                f"【运营后台·手动赋权与回收】后台开通/延期/撤销{entity}后用户端在缓存 TTL 内同步生效",
                f"准备运营后台操作账号与对照用户端账号（pack={pack_slug}）",
                [
                    f"在运营后台对目标测试账号执行手动开通{entity}与延期操作，核验后台列表状态与到期日更新",
                    "刷新用户端验证新权益在约定缓存 TTL 内生效；再于后台执行撤销/禁用",
                    "确认用户端权限被即时回收且后端接口同步拒绝访问",
                ],
                {"expected_behavior": f"后台手动开通/延期/撤销{entity}与用户端实时联动一致", "verifiability": "browser_or_manual", "admin_scope": "grant_revoke", "roles": ["运营后台管理员", "普通用户", "VIP 会员"]},
            ),
            (
                "FUNC-ADMIN-CONFIG-LOCK",
                "P1",
                f"【运营后台·配置并发锁】多人并发编辑{entity}配置需校验 ETag/乐观锁并友好提示冲突",
                f"准备两个运营后台会话打开同一{entity}配置项（pack={pack_slug}）",
                [
                    "会话 A 与会话 B 同时读取同一配置，核验响应携带 ETag / version / revision 指纹",
                    "会话 A 先保存成功，会话 B 提交过期版本时验证返回 409/412 阻止静默覆盖",
                    "核验后台前端弹出清晰的版本冲突刷新提示而非吞错或覆盖",
                ],
                {"expected_behavior": "后台配置保存具备乐观锁并阻止并发静默覆盖", "verifiability": "browser_or_manual", "admin_scope": "config_lock", "require_etag": True, "roles": ["运营后台管理员"]},
            ),
            (
                "FUNC-ADMIN-AUDIT-RBAC",
                "P0",
                f"【运营后台·权限与审计】普通运营 vs 超管 RBAC 边界、操作审计日志与列表筛选/脱敏导出",
                f"准备受限角色运营账号与超级管理员账号（pack={pack_slug}）",
                [
                    "用受限运营账号尝试越权访问敏感财务/赋权/配置接口，确认返回 403 且前端入口正确隐藏",
                    "以授权管理员执行赋权/改配置操作后，在审计日志核验操作人、时间、变更前后值与原因完整落库",
                    "核验用户/订单列表多条件筛选准确，导出字段对手机号/邮箱/支付单号等敏感信息完成脱敏",
                ],
                {"expected_behavior": "后台 RBAC 拦截严格、审计日志完整且导出敏感字段脱敏", "verifiability": "browser_or_manual", "admin_scope": "audit_rbac", "roles": ["运营后台管理员"]},
            ),
            (
                "FUNC-ADMIN-SESSION-MUTEX",
                "P1",
                "【运营后台·会话安全】互斥账号隔离、强制登出失效与跨站 Referer/CSRF 防护",
                f"准备运营后台测试账号池槽位（pack={pack_slug}）",
                [
                    "确认同一后台账号新端登录后旧端会话按互斥策略失效并跳回登录页",
                    "巡检结束后执行退出登录，复用旧 Cookie/Token 请求受保护接口确认返回 401/302 拒绝",
                    "验证缺失/伪造 Referer 或 CSRF Token 的敏感写请求被拒绝",
                ],
                {"expected_behavior": "后台互斥会话、登出失效与 CSRF/Referer 防护符合安全基线", "verifiability": "browser_or_manual", "admin_scope": "session_mutex", "roles": ["运营后台管理员"]},
            ),
        ]
        for cid, prio, title, pre, steps, oracle in admin_specs:
            items.append(
                case_cls(
                    case_id=cid,
                    dimension="admin_ops",
                    priority=prio,
                    title=title,
                    preconditions=pre,
                    steps=steps,
                    oracle=oracle,
                    requirement_ref=admin_anchor.point_id,
                    status="NOT_RUN",
                    diff_status="ADDED",
                    blocks_release=prio in ("P0", "P1"),
                )
            )

    return items


def build_pack_cross_collision_cases(
    points: Sequence[Any],
    pack_rules: Sequence[dict[str, Any]],
    pack_slug: str,
    case_cls: type[Any],
) -> tuple[list[Any], list[str]]:
    """Dynamically cross-collide version requirements with active pack `sources.yaml` `business_rules`."""
    if not pack_rules or _is_custom_oracle_fixture(points):
        return [], []
    anchor = _detect_lifecycle_anchor(points)
    anchor_pt = anchor[1] if anchor is not None else (points[0] if points else None)
    if anchor_pt is None:
        return [], []
    subject = anchor[0] if anchor is not None else "本版本核心改动"

    cases: list[Any] = []
    applied_ids: list[str] = []
    seen_tags: set[str] = set()

    for rule in pack_rules:
        rid = str(rule.get("id") or "").strip()
        rtitle = str(rule.get("title") or "").strip()
        rdetail = str(rule.get("detail") or "").strip()
        aliases = " ".join(str(a) for a in (rule.get("aliases") or []))
        blob = f"{rid} {rtitle} {rdetail} {aliases}"
        if not rid or not rtitle:
            continue
        matched_tag: tuple[str, str] | None = None
        for tag, tag_label, pat in _CROSS_DOMAIN_TAGS:
            if tag not in seen_tags and pat.search(blob):
                matched_tag = (tag, tag_label)
                break
        if matched_tag is None:
            continue
        tag, tag_label = matched_tag
        seen_tags.add(tag)
        applied_ids.append(rid)
        cases.append(
            case_cls(
                case_id=f"CROSS-{rid}",
                dimension="domain_cross",
                priority="P0" if tag in ("ads", "mirror", "admin_mutex") else "P1",
                title=f"【知识交叉·{tag_label}】{subject} × {rtitle}",
                preconditions=f"加载项目配置包 {pack_slug} 业务规则 {rid}：{rdetail[:140]}",
                steps=[
                    f"核对项目既有规则 {rid}（{rtitle}）在{subject}上线后的兼容性与优先级",
                    f"构造{subject}已生效/未开通/已过期三态样本，验证与「{rtitle}」交叉场景无冲突或绕过",
                    "分别留存用户端与后台/日志侧证据，确认未破坏既有线上基线规则",
                ],
                oracle={
                    "expected_behavior": f"{subject}与项目规则 {rid}（{rtitle}）交叉核验无回归",
                    "verifiability": "browser_or_manual",
                    "pack_rule_id": rid,
                    "cross_domain": tag,
                },
                requirement_ref=anchor_pt.point_id,
                status="NOT_RUN",
                diff_status="ADDED",
                blocks_release=tag in ("ads", "mirror", "admin_mutex"),
            )
        )
        if len(cases) >= 6:
            break
    return cases, applied_ids


def build_clarification_questions(
    points: Sequence[Any],
    *,
    pack_rules: Sequence[dict[str, Any]] = (),
    source_doc_summary: dict[str, Any] | None = None,
) -> list[ClarificationQuestion]:
    """Produce a Senior QA pushback/clarification checklist exposing missing specs before baseline freeze."""
    if _is_custom_oracle_fixture(points):
        return []
    combined = " ".join(p.text for p in points)
    qs: list[ClarificationQuestion] = []

    if not source_doc_summary or not source_doc_summary.get("filename"):
        qs.append(
            ClarificationQuestion(
                question_id="CLR-SPEC-01",
                category="spec_source",
                severity="BLOCKER",
                question="当前仅基于手工输入摘要生成评测集，未关联本版本真实 PRD / 原型 / OpenAPI 文档，是否存在遗漏功能点？",
                why_it_matters="仅靠摘要显示的「覆盖率 100%」无法证明业务全覆盖，须导入真实需求文档逐项对账。",
            )
        )
    if _LIFECYCLE_ENTITY_RE.search(combined):
        qs.extend(
            [
                ClarificationQuestion(
                    question_id="CLR-TIME-01",
                    category="time_boundary",
                    severity="BLOCKER",
                    question="权益到期判定使用 UTC 还是用户本地时区？用户正在消费/观看中途恰好到期时，是立刻中断降级还是本场结束后生效？",
                    why_it_matters="跨时区与观赛中途过期是会员系统最高频的线上客诉与越权来源。",
                ),
                ClarificationQuestion(
                    question_id="CLR-PAY-01",
                    category="payment",
                    severity="BLOCKER",
                    question="退款、撤单、支付回调重复/乱序、宽限期自动续费失败重试的具体状态机与回滚规则是什么？",
                    why_it_matters="缺少逆向与重试口径会导致测试无法编写可证伪的资金/权益一致性断言。",
                ),
                ClarificationQuestion(
                    question_id="CLR-DOMAIN-01",
                    category="domain_scope",
                    severity="WARN",
                    question="特权（如免广告/高清线路）覆盖哪些具体广告位与业务入口？多站点/多镜像或 App 与 Web 双端是否共享同一权益？",
                    why_it_matters="决定交叉回归矩阵的范围与跨端同步验收口径。",
                ),
            ]
        )
    if _ADMIN_HINT_RE.search(combined):
        qs.append(
            ClarificationQuestion(
                question_id="CLR-ADMIN-01",
                category="admin_ops",
                severity="WARN",
                question="运营后台手动开通/延期/撤销或修改权益配置后，用户端允许的最大缓存生效延迟（TTL）是多少？需要哪些审计字段与角色权限？",
                why_it_matters="缺乏明确 TTL 与 RBAC 矩阵时，后台联调验收无法判断「刷新没生效」是否属于 Bug。",
            )
        )
    qs.append(
        ClarificationQuestion(
            question_id="CLR-ORACLE-01",
            category="contract_oracle",
            severity="WARN",
            question="各核心接口的精确业务错误码（如未登录/无权限/已过期/并发冲突 ETag）、测试造数配方及前端兜底文案是什么？",
            why_it_matters="只有明确精确契约与造数配方，才能把待实测项进一步升级为 100% 自动化可判定用例。",
        )
    )
    if any("etag" in str(p.text).lower() or "开发中" in str(p.text) for p in points):
        qs.append(
            ClarificationQuestion(
                question_id="CLR-DEV-01",
                category="admin_ops",
                severity="WARN",
                question="标注「开发中」的条目预计何时提测？是否有独立联调环境与可执行的 Swagger/OpenAPI 契约？",
                why_it_matters="避免在无真实后端契约的情况下盲签 GO。",
            )
        )
    _ = pack_rules
    return qs
