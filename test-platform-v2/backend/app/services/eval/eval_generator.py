"""First-Principles 7-Dimension Eval Set Generator + KB Conflict Detector."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.eval_set import EvalItem, EvalSet, KnowledgePatch
from app.models.knowledge import KnowledgeEntity, KnowledgeRelation, KnowledgeSource
from app.models.lanhu_evidence import LanhuEvidencePage
from app.models.requirement import RequirementDocument
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.react_agent import load_pack_api_catalog
from app.services import ai_client
from app.services.eval import planning
from app.services.eval.eval_scorer import (
    ALL_7_DIMENSIONS,
    DIMENSION_LABELS,
    SCOPE_PROFILE_DIMENSIONS,
    score_eval_set_quality,
)
from app.services.knowledge import search_service

_EVAL_GEN_SYSTEM_PROMPT = """你是一名世界顶级的资深测试架构师（Senior QA Evaluator）。
你会收到新需求拆解后的验收点（AC）、当前有效知识库检索结果（历史规则/XMind用例/页面规范/接口目录）和目标裁剪档位（lite/standard/full）。
请严格输出一个合法 JSON 对象，按启用的风险维度生成可执行、强溯源、客观可机判的评测集：
{
  "items": [
    {
      "dimension": "contract|state_machine|boundary_negative|compatibility_blast|security_invariant|resilience_concurrency|client_ux",
      "priority": "P0|P1|P2",
      "is_hard_gate": true,
      "title": "评测项标题",
      "ac_ref": "AC-1",
      "preconditions": "前置账号/数据与清理回滚",
      "target_clients": ["api", "desktop_chromium", "android_real_chrome", "ios_real_safari"],
      "execution_mode": "react_agent|suite_step|mobile_probe|manual_only",
      "instruction": "具体可执行指令",
      "oracle_expected": "精确可机判的客观预期（禁止写显示正常/符合预期）",
      "oracle_checks": ["HTTP 200", "horizontal_overflow == false", "console_errors == 0"]
    }
  ],
  "ambiguities": ["需求未明确定义的歧义点（如未登录点击行为、异常超时策略等）"],
  "kb_conflicts": [
    {"old_title": "旧知识标题", "operation": "update|supersede|add", "card_type": "business_rule|page_spec|domain_glossary|user_journey", "proposed_title": "新标题", "proposed_content": "新内容", "reason": "冲突说明"}
  ]
}
"""


def extract_atomic_acs(requirement_text: str) -> list[dict[str, str]]:
    """Split a requirement document or NL brief into atomic Acceptance Criteria (AC-1..AC-N)."""
    points: list[str] = []
    for line in requirement_text.splitlines():
        clean = re.sub(r"^(?:#{1,6}\s+|[-*•]+\s*|\d+[.、)）](?!\d)\s*)", "", line.strip())
        points.extend(part.strip() for part in re.split(r"[。；;！!？]+|[，,](?=\s*(?:切|再|返回|非会员|会员|未登录|禁止|不得|刷新|当|如果|否则|必须|登录|同时|并且|验证|所有))", clean) if part.strip())
    if len(points) > 300 or len(requirement_text) > 60000:
        raise ValueError("需求超过 300 个验收点或 60000 字，请按模块分批评测")
    return [{"id": f"AC-{i}", "text": text} for i, text in enumerate(points, 1)]


def _gather_requirement_text(
    db: Session,
    project_id: int,
    *,
    requirement_text: str,
    requirement_id: int | None,
    lanhu_job_id: int | None,
) -> tuple[str, dict[str, Any]]:
    chunks: list[str] = []
    refs: dict[str, Any] = {
        "requirement_id": requirement_id,
        "lanhu_job_id": lanhu_job_id,
        "has_inline_text": bool((requirement_text or "").strip()),
    }
    if (requirement_text or "").strip():
        chunks.append(requirement_text.strip())
    if requirement_id is not None:
        doc = db.get(RequirementDocument, requirement_id)
        if not doc or int(doc.project_id) != int(project_id) or not (doc.content or "").strip():
            raise ValueError("指定需求文档不可用或为空，不能忽略该来源")
        if doc:
            refs["requirement_title"] = doc.title
            chunks.append(f"# {doc.title}\n{(doc.content or '')}")
    if lanhu_job_id is not None:
        pages = list(
            db.scalars(
                select(LanhuEvidencePage)
                .where(
                    LanhuEvidencePage.project_id == project_id,
                    LanhuEvidencePage.job_id == lanhu_job_id,
                )
                .order_by(LanhuEvidencePage.order_index.asc())
                .limit(101)
            ).all()
        )
        if not pages or any(not (page.merged_text or page.dom_text or page.ocr_text or "").strip() for page in pages):
            raise ValueError("指定蓝湖任务缺失或包含空页面，请补齐来源")
        if len(pages) > 100:
            raise ValueError("蓝湖页面超过 100 页，请分批评测")
        refs["lanhu_page_count"] = len(pages)
        for p in pages:
            body = (p.merged_text or p.dom_text or p.ocr_text or "").strip()
            if body:
                chunks.append(f"## 蓝湖页面：{p.page_name or p.page_path}\n{body}")
    return "\n\n".join(chunks).strip(), refs


def _detect_kb_context_and_impact(
    db: Session,
    project_id: int,
    query: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    kb_hits: list[dict[str, Any]] = []
    impact_modules: list[str] = []
    try:
        hits = search_service.hybrid_search(db, project_id=project_id, query=query[:300], top_k=8, exclude_superseded=True)
        for h in hits:
            kb_hits.append(
                {
                    "source_id": h.source_id,
                    "chunk_id": h.chunk_id,
                    "chunk_type": h.chunk_type,
                    "title": h.title,
                    "source_name": h.source_name,
                    "snippet": h.snippet[:320],
                    "score": round(h.score, 4),
                }
            )
    except Exception as exc:
        logging.getLogger(__name__).debug("Knowledge search unavailable for evaluation: %s", type(exc).__name__)

    try:
        seeds = select(KnowledgeEntity.id).where(
            KnowledgeEntity.project_id == project_id,
            KnowledgeEntity.review_status == "approved",
            KnowledgeEntity.source_id.in_([h["source_id"] for h in kb_hits]),
        )
        rels = list(
            db.scalars(
                select(KnowledgeRelation)
                .where(KnowledgeRelation.project_id == project_id, KnowledgeRelation.review_status == "approved",
                       KnowledgeRelation.from_entity_id.in_(seeds) | KnowledgeRelation.to_entity_id.in_(seeds))
                .order_by(KnowledgeRelation.id)
                .limit(50)
            ).all()
        )
        if rels:
            ent_ids = {r.from_entity_id for r in rels} | {r.to_entity_id for r in rels}
            ents = list(
                db.scalars(
                    select(KnowledgeEntity).where(KnowledgeEntity.id.in_(ent_ids),
                        KnowledgeEntity.project_id == project_id, KnowledgeEntity.review_status == "approved")
                    .order_by(KnowledgeEntity.id)
                ).all()
            )
            impact_modules = [e.name for e in ents if e.entity_type in {"service", "page_spec", "api"}][:12]
    except Exception as exc:
        logging.getLogger(__name__).debug("Knowledge relation lookup unavailable: %s", type(exc).__name__)
    return kb_hits, impact_modules


def _build_deterministic_7dim_items(
    *,
    acs: list[dict[str, str]],
    enabled_dims: tuple[str, ...],
    kb_hits: list[dict[str, Any]],
    target_clients: list[str],
    pack_web_url: str,
    title: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Deterministic, high-signal 7-dimension Eval Set generator (zero LLM hallucination)."""
    items: list[dict[str, Any]] = []
    kb_ids = [h["source_id"] for h in kb_hits[:3]]
    xmind_ref = next((h["title"] for h in kb_hits if h.get("chunk_type") == "xmind_case"), "")
    mobile_clients = [c for c in target_clients if c != "api"] or ["desktop_chromium", "android_real_chrome", "ios_real_safari"]

    if "contract" in enabled_dims:
        for ac in acs:
            items.append(
                {
                    "dimension": "contract",
                    "priority": planning.priority(ac["text"]),
                    "is_hard_gate": planning.priority(ac["text"]) == "P0",
                    "title": f"[{ac['id']}] 正向闭环验证：{ac['text'][:80]}",
                    "source_trace": {"ac_ref": ac["id"], "kb_source_ids": kb_ids},
                    "preconditions": "测试环境（test）可用；公开只读或受控测试账号已就绪，执行后刷新回读确认持久化一致",
                    "target_clients": target_clients,
                    "execution_mode": "react_agent",
                    "executable_spec": {"instruction": f"验证 {ac['text']}，并刷新回读确认数据与页面展示一致", "url": pack_web_url},
                    "oracle": {
                        "expected": f"HTTP 200 且页面/接口返回满足「{ac['text']}」，刷新回读一致且无 4xx/5xx 报错",
                        "checks": ["http_status == 200", "no_console_errors", "no_http_errors", "readback_consistent"],
                    },
                }
            )

    if "state_machine" in enabled_dims:
        items.append(
            {
                "dimension": "state_machine",
                "priority": "P1",
                "is_hard_gate": False,
                "title": f"状态机流转与非法跳转校验：{title[:60]}",
                "source_trace": {"ac_ref": acs[0]["id"] if acs else "AC-1", "kb_source_ids": kb_ids},
                "preconditions": "准备初始态/进行态/终态业务对象，确认异常中断或撤销后可恢复原态",
                "target_clients": ["api", "desktop_chromium"],
                "execution_mode": "react_agent",
                "executable_spec": {"instruction": f"核验「{title}」涉及的业务对象状态流转，验证重复触发与非法状态跳转被正确拒绝"},
                "oracle": {
                    "expected": "合法状态流转返回 200 且状态更新生效；非法跳转返回明确业务错误码且不残留脏数据",
                    "checks": ["valid_transition_200", "invalid_transition_rejected", "no_dirty_state"],
                },
            }
        )

    if "boundary_negative" in enabled_dims:
        items.append(
            {
                "dimension": "boundary_negative",
                "priority": "P1",
                "is_hard_gate": False,
                "title": f"边界值与逆向非法参数拒绝：{title[:60]}",
                "source_trace": {"ac_ref": acs[0]["id"] if acs else "AC-1", "kb_source_ids": kb_ids, "xmind_ref": xmind_ref},
                "preconditions": "构造空值、超长字符、越界页码/ID、无效枚举等非法输入",
                "target_clients": ["api"],
                "execution_mode": "react_agent",
                "executable_spec": {"instruction": f"针对「{title}」发送空值/不存在ID/非法参数只读探测，验证优雅拒绝"},
                "oracle": {
                    "expected": "返回 4xx 或明确业务错误码，禁止 500 堆栈泄露、禁止产生脏数据",
                    "checks": ["status_not_5xx", "no_stacktrace_leak", "graceful_error_message"],
                },
            }
        )

    if "compatibility_blast" in enabled_dims:
        items.append(
            {
                "dimension": "compatibility_blast",
                "priority": "P0",
                "is_hard_gate": True,
                "title": f"存量数据兼容与上下游核心链路回归：{title[:56]}",
                "source_trace": {"ac_ref": acs[0]["id"] if acs else "AC-1", "kb_source_ids": kb_ids, "xmind_ref": xmind_ref},
                "preconditions": "复用历史存量数据与跨站点/跨球类隔离规则（ADR-0033）",
                "target_clients": ["api", "desktop_chromium"],
                "execution_mode": "suite_step",
                "executable_spec": {"suite_id": "smoke-core", "instruction": f"执行主链路冒烟并核对「{title}」未破坏存量数据与多站隔离"},
                "oracle": {
                    "expected": "主链路回归全部 PASS，存量记录展示完整，未出现跨站/跨球类数据串台",
                    "checks": ["smoke_core_pass", "no_cross_site_leak", "legacy_data_intact"],
                },
            }
        )

    if "security_invariant" in enabled_dims:
        items.append(
            {
                "dimension": "security_invariant",
                "priority": "P0",
                "is_hard_gate": True,
                "title": f"未登录越权、权限边界与禁写红线防护：{title[:54]}",
                "source_trace": {"ac_ref": acs[0]["id"] if acs else "AC-1", "kb_source_ids": kb_ids},
                "preconditions": "分别使用匿名态与普通用户态探测受保护接口与敏感路径",
                "target_clients": ["api"],
                "execution_mode": "react_agent",
                "executable_spec": {"instruction": f"验证「{title}」在未登录或无权限态下拒绝越权访问，且响应不含 token/password 明文"},
                "oracle": {
                    "expected": "未授权访问返回 401/403，严禁越权读写他人数据，响应体无敏感凭证泄露",
                    "checks": ["unauth_returns_401_or_403", "no_secret_leak", "denied_paths_blocked"],
                },
            }
        )

    if "resilience_concurrency" in enabled_dims:
        items.append(
            {
                "dimension": "resilience_concurrency",
                "priority": "P1",
                "is_hard_gate": False,
                "title": f"重复提交幂等、刷新恢复与异常降级：{title[:56]}",
                "source_trace": {"ac_ref": acs[0]["id"] if acs else "AC-1", "kb_source_ids": kb_ids},
                "preconditions": "模拟连续点击、页面刷新重进及接口超时/500 降级场景",
                "target_clients": ["desktop_chromium", "android_real_chrome"],
                "execution_mode": "react_agent",
                "executable_spec": {"instruction": f"验证「{title}」在页面刷新与重复触发下保持幂等与状态自愈"},
                "oracle": {
                    "expected": "重复触发不产生重复记录，页面刷新后状态一致，无未捕获 PageError",
                    "checks": ["idempotent_submit", "state_recovered_after_reload", "no_pageerror"],
                },
            }
        )

    if "client_ux" in enabled_dims:
        items.append(
            {
                "dimension": "client_ux",
                "priority": "P1",
                "is_hard_gate": False,
                "title": f"多端真机渲染、交互防遮挡与移动端体验体检：{title[:50]}",
                "source_trace": {"ac_ref": acs[0]["id"] if acs else "AC-1", "kb_source_ids": kb_ids},
                "preconditions": "在桌面 Chromium 与本地 Android Chrome / iPhone Safari 真机打开测试页",
                "target_clients": mobile_clients,
                "execution_mode": "mobile_probe",
                "executable_spec": {"url": pack_web_url, "instruction": f"在真实移动浏览器验证「{title}」布局、无水平溢出、无破图、无广告遮挡与首屏加载"},
                "oracle": {
                    "expected": "HTTP 200、horizontal_overflow == false、broken_images == 0、undefined_iframes == 0、console_errors == 0",
                    "checks": ["http_status == 200", "horizontal_overflow == false", "broken_images == 0", "undefined_iframes == 0", "no_console_errors"],
                },
            }
        )

    ambiguities = [
        "请确认：未登录用户在移动端触发本需求核心交互时，是跳转登录页还是弹出登录弹窗？",
        "请确认：历史存量数据在本版本上线后的默认展示口径与空态文案是什么？",
        "请确认：接口超时或弱网加载失败时，前端是否需要展示重试按钮及具体错误提示？",
    ]
    return items, ambiguities


def generate_eval_set(
    db: Session,
    project_id: int,
    *,
    pack_slug: str = "demo-webapp",
    title: str = "",
    requirement_text: str = "",
    requirement_id: int | None = None,
    lanhu_job_id: int | None = None,
    version_task_id: int | None = None,
    target_version: str = "",
    scope_profile: str = "standard",
    target_clients: list[str] | None = None,
    user_id: int = 0,
    use_ai: bool = True,
    git_base: str | None = None,
    git_head: str | None = None,
    openapi_before: dict | None = None,
    openapi_after: dict | None = None,
) -> EvalSet:
    """Generate a complete 7-dimension EvalSet with Layer-1 quality score and KB conflict patches."""
    profile = scope_profile.strip().lower() if scope_profile else "standard"
    from app.services.eval import strategy

    if profile == "mobile_h5":
        if any(v is not None for v in (git_base, git_head, openapi_before, openapi_after)):
            raise ValueError("变更分析请使用通用需求入口")
        from app.services.eval.mobile_h5 import create_plan

        return create_plan(db, project_id, user_id, pack_slug, target_version, version_task_id)
    if profile not in SCOPE_PROFILE_DIMENSIONS:
        raise ValueError(f"scope_profile 必须为 {list(SCOPE_PROFILE_DIMENSIONS.keys())} 之一")

    combined_req, source_refs = _gather_requirement_text(
        db,
        project_id,
        requirement_text=requirement_text,
        requirement_id=requirement_id,
        lanhu_job_id=lanhu_job_id,
    )
    if not combined_req:
        raise ValueError("请提供需求文本、需求文档 ID 或蓝湖任务 ID")

    from app.services.eval.requirements import clauses
    source_refs["source_clauses"] = clauses(combined_req)
    acs = extract_atomic_acs(combined_req)
    if not acs:
        raise ValueError("需求中没有可识别的验收点")
    enabled_dims = SCOPE_PROFILE_DIMENSIONS[profile]
    skipped_dims = [d for d in ALL_7_DIMENSIONS if d not in enabled_dims]
    exclusions = [
        {
            "type": "scope_profile_tailoring",
            "dimension": d,
            "label": DIMENSION_LABELS.get(d, d),
            "reason": f"当前选用 {profile} 裁剪档位，显式跳过该维度（可在审核时切换为 full 补全）",
        }
        for d in skipped_dims
    ]

    packs = discover_packs()
    pack = packs.get(pack_slug)
    api_paths: set[str] = set()
    pack_web_url = ""
    if pack is not None:
        api_paths = {str(e.get("path") or "") for e in load_pack_api_catalog(pack) if e.get("path")}
        env_test = pack.environments.get("test")
        pack_web_url = env_test.web_url if env_test else ""

    kb_hits, impact_modules = _detect_kb_context_and_impact(db, project_id, combined_req)
    clients = planning.targets(combined_req, target_clients)
    impact = strategy.collect(db, project_id, combined_req, impact_modules, clients,
                              git_base=git_base, git_head=git_head,
                              openapi_before=openapi_before, openapi_after=openapi_after)
    source_refs["strategy"] = impact
    from app.services.eval import care
    bound = care.plan(pack_slug, combined_req, clients, source_refs)
    if not bound:
        bound = planning.news_plan(pack_slug, combined_req, clients, expand=strategy.extend_news(impact))
    source_refs["requested_clients"] = clients
    source_refs["impact_modules"] = impact_modules
    clean_title = (title or source_refs.get("requirement_title") or acs[0]["text"][:48] or "新需求评测集").strip()

    raw_items, ambiguities = _build_deterministic_7dim_items(
        acs=acs,
        enabled_dims=enabled_dims,
        kb_hits=kb_hits,
        target_clients=clients,
        pack_web_url=pack_web_url,
        title=clean_title,
    )
    kb_conflicts: list[dict[str, Any]] = []

    used_model = False
    if use_ai and not bound:
        try:
            llm_payload = {
                "title": clean_title,
                "target_version": target_version,
                "scope_profile": profile,
                "enabled_dimensions": list(enabled_dims),
                "atomic_acs": acs,
                "kb_hits": kb_hits[:6],
                "impact_modules": impact_modules[:8],
                "target_clients": clients,
            }
            message = json.dumps(llm_payload, ensure_ascii=False)
            if len(message) > 14000:
                raise ValueError("使用完整规则生成，避免截断模型输入")
            resp = ai_client.chat_completions_full(
                db,
                project_id,
                system_prompt=_EVAL_GEN_SYSTEM_PROMPT,
                user_message=message,
                max_tokens=2800,
                temperature=0.15,
                json_mode=True,
            )
            parsed = ai_client.parse_json_object(resp.get("content") or "{}")
            if isinstance(parsed.get("items"), list) and parsed["items"]:
                llm_items = []
                for row in parsed["items"]:
                    dim = str(row.get("dimension") or "contract")
                    if dim not in enabled_dims:
                        continue
                    llm_items.append(
                        {
                            "dimension": dim,
                            "priority": str(row.get("priority") or "P1") if str(row.get("priority") or "") in {"P0", "P1", "P2"} else "P1",
                            "is_hard_gate": bool(row.get("is_hard_gate")) or str(row.get("priority")) == "P0",
                            "title": str(row.get("title") or "未命名评测项")[:220],
                            "source_trace": {"model":True, "ac_ref": row.get("ac_ref") or "", "kb_source_ids": [h["source_id"] for h in kb_hits[:2]]},
                            "preconditions": str(row.get("preconditions") or "测试环境就绪"),
                            "target_clients": list(row.get("target_clients") or clients),
                            "execution_mode": str(row.get("execution_mode") or "react_agent"),
                            "executable_spec": {"instruction": str(row.get("instruction") or row.get("title") or ""), "url": pack_web_url},
                            "oracle": {
                                "expected": str(row.get("oracle_expected") or ""),
                                "checks": list(row.get("oracle_checks") or []),
                            },
                        }
                    )
                if llm_items:
                    raw_items = llm_items
                    used_model = True
            if isinstance(parsed.get("ambiguities"), list) and parsed["ambiguities"]:
                ambiguities = [str(a) for a in parsed["ambiguities"][:10] if str(a).strip()]
            if isinstance(parsed.get("kb_conflicts"), list):
                kb_conflicts = [c for c in parsed["kb_conflicts"][:6] if isinstance(c, dict)]
        except Exception as exc:
            logging.getLogger(__name__).debug("Using fallback evaluation after generation error: %s", type(exc).__name__)

    if bound:
        acs, raw_items, ambiguities = bound
        exclusions = [{"dimension": dim, "reason":"本次仅核验已明确的业务规则，未测维度不计分"}
                      for dim in ALL_7_DIMENSIONS if not any(it["dimension"] == dim for it in raw_items)]
        source_refs["required_stages"] = [a["phase"] for a in acs if a.get("phase")]
        if "care" in source_refs:
            exclusions.extend(source_refs["care"]["excluded"])
        else:
            source_refs["requested_clients"] = raw_items[0]["target_clients"]
    else:
        planning.normalize(raw_items,acs,clients,ambiguities)

    for idx, it in enumerate(raw_items, start=1):
        it["item_code"] = f"EV-{idx:03d}"

    quality = score_eval_set_quality(
        raw_items,
        ac_ids=[a["id"] for a in acs],
        scope_profile=profile,
        api_catalog_paths=api_paths,
        expected_impact_modules=impact_modules,
    )

    # Auto-remediation pass when Layer-1 quality score < 80 (design §4.2)
    if not bound and (not quality["passed_threshold"] or quality["missing_ac_ids"]):
        ac_map = {a["id"]: a["text"] for a in acs}
        kb_ids = [h["source_id"] for h in kb_hits[:3]]
        # 1. Fill missing ACs
        for missing_ac in quality.get("missing_ac_ids") or []:
            ac_txt = ac_map.get(missing_ac, clean_title)
            raw_items.append(
                {
                    "dimension": "contract",
                    "priority": "P1",
                    "is_hard_gate": False,
                    "title": f"[{missing_ac}] 自动补全验收闭环：{ac_txt[:80]}",
                    "source_trace": {"ac_ref": missing_ac, "kb_source_ids": kb_ids},
                    "preconditions": "测试环境就绪，执行后刷新回读验证持久化",
                    "target_clients": clients,
                    "execution_mode": "react_agent",
                    "executable_spec": {"instruction": f"验证 {ac_txt}", "url": pack_web_url},
                    "oracle": {
                        "expected": f"HTTP 200 且满足「{ac_txt}」，刷新回读一致且无报错",
                        "checks": ["http_status == 200", "no_console_errors", "readback_consistent"],
                    },
                }
            )
        # 2. Vague expectations require a human decision. HTTP alone cannot prove them.
        vague_set = set(quality.get("vague_item_codes") or [])
        for it in raw_items:
            if it.get("item_code") in vague_set:
                it["execution_mode"] = "manual_only"
        # 3. Ensure required dimensions present for profile
        present_dims = {it.get("dimension") for it in raw_items}
        fallback_items, _ = _build_deterministic_7dim_items(
            acs=acs,
            enabled_dims=enabled_dims,
            kb_hits=kb_hits,
            target_clients=clients,
            pack_web_url=pack_web_url,
            title=clean_title,
        )
        for fb in fallback_items:
            if fb["dimension"] not in present_dims:
                raw_items.append(fb)
                present_dims.add(fb["dimension"])

        for idx, it in enumerate(raw_items, start=1):
            it["item_code"] = f"EV-{idx:03d}"
        planning.normalize([it for it in raw_items if it["execution_mode"] != "manual_only"],acs,clients,ambiguities)
        ambiguities = list(dict.fromkeys(ambiguities))
        quality = score_eval_set_quality(
            raw_items,
            ac_ids=[a["id"] for a in acs],
            scope_profile=profile,
            api_catalog_paths=api_paths,
            expected_impact_modules=impact_modules,
        )
        quality["auto_remediated"] = True

    from app.core.target_env import is_primary_pack

    if (is_primary_pack(pack_slug) and "care" not in source_refs
            and re.search("资讯|新闻",combined_req) and re.search("多站点|其他站点|各站点",combined_req)):
        from app.services.eval import site_evidence
        extra=site_evidence.item(pack_slug,f"EV-{len(raw_items)+1:03d}")
        source_refs["site_matrix"]=extra["item_code"]
        raw_items.append(extra)
    strategy.apply(impact, raw_items, combined_req)
    if impact["risks"] or source_refs.get("site_matrix"):
        exclusions = [v for v in exclusions if v.get("dimension") != "compatibility_blast"]
        quality = score_eval_set_quality(
            raw_items, ac_ids=[a["id"] for a in acs], scope_profile=profile,
            api_catalog_paths=api_paths, expected_impact_modules=impact_modules,
        )
    if "care" in source_refs:
        source_refs["care"]["signature"]=care.signature(raw_items)
    source_refs["requirement_sha256"] = hashlib.sha256(combined_req.encode()).hexdigest()
    source_refs["kb_versions"] = [
        {"id": src.id, "version": src.version, "updated_at": str(src.updated_at)}
        for src in db.scalars(select(KnowledgeSource).where(
            KnowledgeSource.project_id == project_id, KnowledgeSource.id.in_([hit["source_id"] for hit in kb_hits]),
        ).order_by(KnowledgeSource.id))
    ]
    source_refs["generation"] = "business_rules" if bound else ("model" if used_model else "rules")
    eval_set = EvalSet(
        project_id=project_id,
        version_task_id=version_task_id,
        pack_slug=pack_slug,
        target_version=target_version.strip(),
        title=clean_title,
        scope_profile=profile,
        status="in_review",
        source_refs_json=json.dumps({**source_refs, "acs": acs, "kb_hit_count": len(kb_hits)}, ensure_ascii=False),
        quality_score=float(quality["total_score"]),
        quality_breakdown_json=json.dumps(quality, ensure_ascii=False),
        ambiguities_json=json.dumps(ambiguities, ensure_ascii=False),
        exclusions_json=json.dumps(exclusions, ensure_ascii=False),
        release_verdict="PENDING",
        created_by=user_id,
    )
    db.add(eval_set)
    db.flush()

    for it in raw_items:
        db.add(
            EvalItem(
                eval_set_id=eval_set.id,
                item_code=it["item_code"],
                dimension=it["dimension"],
                priority=it["priority"],
                is_hard_gate=bool(it["is_hard_gate"]),
                title=it["title"],
                source_trace_json=json.dumps(it.get("source_trace") or {}, ensure_ascii=False),
                preconditions=str(it.get("preconditions") or ""),
                target_clients_json=json.dumps(it.get("target_clients") or clients, ensure_ascii=False),
                execution_mode=str(it.get("execution_mode") or "react_agent"),
                executable_spec_json=json.dumps(it.get("executable_spec") or {}, ensure_ascii=False),
                oracle_json=json.dumps(it.get("oracle") or {}, ensure_ascii=False),
                review_action="keep",
                execution_outcome="NOT_RUN",
            )
        )

    for conf in kb_conflicts:
        db.add(
            KnowledgePatch(
                project_id=project_id,
                eval_set_id=eval_set.id,
                target_version=target_version.strip(),
                trigger_source="req_kb_diff",
                operation=str(conf.get("operation") or "update"),
                card_type=str(conf.get("card_type") or "business_rule"),
                proposed_title=str(conf.get("proposed_title") or clean_title)[:180],
                proposed_content=str(conf.get("proposed_content") or "")[:10000],
                reason=str(conf.get("reason") or "新需求与既有知识库规则存在差异"),
                status="pending",
            )
        )
    if not kb_conflicts and kb_hits:
        db.add(
            KnowledgePatch(
                project_id=project_id,
                eval_set_id=eval_set.id,
                target_version=target_version.strip(),
                trigger_source="req_kb_diff",
                operation="update" if target_version else "add",
                target_source_id=kb_hits[0].get("source_id"),
                card_type="user_journey",
                proposed_title=f"版本需求链路：{clean_title[:120]}",
                proposed_content=combined_req[:4000],
                reason=f"来自评测集 #{eval_set.id} 的新需求知识增量（命中最相近旧知识：{kb_hits[0].get('title', '')}）",
                status="pending",
            )
        )

    db.flush()
    return eval_set
