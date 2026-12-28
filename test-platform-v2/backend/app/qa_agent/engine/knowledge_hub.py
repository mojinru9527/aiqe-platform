"""Unified Test Knowledge Hub (K1): Multi-Source Retrieval, Doc Chunking, Custom Rules & Env-Blocker Guard.

Bridges three previously siloed knowledge sources under one generic retrieval interface:
  1. Active Project Pack (rules, Markdown docs split by heading/paragraph, API catalog)
  2. Platform RAG Hybrid Search (`services/knowledge`) & LLM-Wiki (`services/wiki`)
  3. Flywheel feedback logs (`QaKnowledgeFeedbackLog`), approved self-heals & Defect Ledger guards

100% generic platform core — never mutates tracked public packs on disk.
"""

from __future__ import annotations

import logging

import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.qa_governance import QaDefectLedger, QaKnowledgeFeedbackLog
from app.qa_agent.engine.flywheel import (
    load_approved_selector_overrides,
    load_effective_knowledge_rules,
)
from app.qa_agent.schema import ProjectPackConfig

_ENV_BLOCKER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"connecterror|connectionrefused|connectionreset|getaddrinfo\s+failed|nameresolutionerror", re.I),
    re.compile(r"errno\s*11001|errno\s*111|errno\s*10061|network\s+is\s+unreachable|connecttimeout|readtimeout", re.I),
    re.compile(r"account_lease_unavailable|no_available_account|suite_not_found|unknown_environment", re.I),
    re.compile(
        r"目标环境不可达|dns\s*解析失败|租约不可用",
        re.I,
    ),
)

_ALLOWED_DEFECT_STATUSES = frozenset({"OPEN", "VERIFIED_FIXED", "WAIVED", "ENV_BLOCKED", "FIXED_PENDING_VERIFY"})
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_WORD_RE = re.compile(r"[a-zA-Z0-9_./:-]{2,}|[\u4e00-\u9fff]+")


def classify_env_blocker(reason: str, root_cause: str = "", http_status: int = 0) -> tuple[bool, str]:
    """Return `(is_env_blocker, friendly_reason)` to prevent filing infra outages as P1 bugs.

    Crucially, once a real HTTP response (`http_status >= 100`) was received from the target
    server (such as HTTP 200 missing security headers or HTTP 4xx/500 application errors),
    it MUST NOT be downgraded from FAIL to ENV_BLOCKED based on LLM prose.
    """
    _ = root_cause
    if http_status and http_status >= 100:
        return False, ""
    raw_reason = (reason or "").strip()
    if not raw_reason:
        return False, ""
    # Playwright element/locator timeouts are functional UI failures, not network outages.
    if re.search(r"locator\.|wait_for_selector|wait_selector|selector\s+timeout", raw_reason, re.I):
        return False, ""
    for pat in _ENV_BLOCKER_PATTERNS:
        if pat.search(raw_reason):
            if re.search(r"getaddrinfo|nameresolution|dns", raw_reason, re.I):
                return True, "环境阻塞：目标域名 DNS 解析失败或内网环境不可达（非业务功能缺陷）"
            if re.search(r"connecterror|connectionrefused|connectionreset|unreachable", raw_reason, re.I):
                return True, "环境阻塞：目标服务连接失败或未启动（非业务功能缺陷）"
            if re.search(r"connecttimeout|readtimeout", raw_reason, re.I):
                return True, "环境阻塞：目标环境网络连接超时（非业务功能缺陷）"
            if re.search(r"account_lease_unavailable|no_available_account", raw_reason, re.I):
                return True, "环境阻塞：测试账号租约暂不可用（非业务功能缺陷）"
            return True, f"环境阻塞：{raw_reason[:240]}"
    return False, ""


def _tokenize_query(query: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for seg in _WORD_RE.findall((query or "").lower()):
        if _CJK_RE.search(seg):
            if len(seg) >= 2 and seg not in seen:
                seen.add(seg)
                terms.append(seg)
            for i in range(max(0, len(seg) - 1)):
                bg = seg[i : i + 2]
                if len(bg) == 2 and bg not in seen:
                    seen.add(bg)
                    terms.append(bg)
        elif seg not in seen:
            seen.add(seg)
            terms.append(seg)
    return terms[:36]


def _score_text(terms: list[str], title: str, body: str) -> float:
    if not terms:
        return 0.0
    tl = (title or "").lower()
    bl = (body or "").lower()
    score = 0.0
    for term in terms:
        weight = min(len(term), 6) / 2.0
        if term in tl:
            score += 2.2 * weight
        if term in bl:
            score += 1.0 * weight
    return round(score, 3)


def _repo_root_from_pack(pack: ProjectPackConfig) -> Path | None:
    if not pack.pack_dir:
        return None
    p = Path(pack.pack_dir).resolve()
    for anc in (p, *p.parents):
        if (anc / ".git").exists() or ((anc / "packs").is_dir() and (anc / "test-platform-v2").is_dir()):
            return anc
    return p.parent.parent if len(p.parents) >= 2 else p


def _resolve_pack_doc_path(pack: ProjectPackConfig, doc_path: str) -> Path:
    if not pack.pack_dir:
        raise APIException(code=404, msg="PACK_DIR_MISSING", http_status=404)
    allowed_list = list(getattr(getattr(pack, "sources", None), "knowledge_docs", None) or ())
    clean_req = (doc_path or "").strip()
    if not clean_req:
        raise APIException(code=400, msg="DOC_PATH_REQUIRED", http_status=400)
    pack_root = Path(pack.pack_dir).resolve()
    repo_root = _repo_root_from_pack(pack)
    candidate = (pack_root / clean_req).resolve()

    inside_pack = False
    try:
        candidate.relative_to(pack_root)
        inside_pack = True
    except ValueError:
        inside_pack = False

    if not inside_pack:
        if clean_req not in allowed_list or repo_root is None:
            raise APIException(code=403, msg="DOC_PATH_FORBIDDEN", http_status=403)
        try:
            candidate.relative_to(repo_root)
        except ValueError as exc:
            raise APIException(code=403, msg="DOC_PATH_FORBIDDEN", http_status=403) from exc

    if not candidate.is_file():
        raise APIException(code=404, msg=f"DOC_NOT_FOUND: {clean_req}", http_status=404)
    return candidate


def chunk_pack_knowledge_docs(pack: ProjectPackConfig, *, max_chunks: int = 80, chunk_chars: int = 520) -> list[dict[str, Any]]:
    """Split pack Markdown docs by heading/paragraph into searchable semantic chunks."""
    if not pack.pack_dir:
        return []
    docs = list(getattr(getattr(pack, "sources", None), "knowledge_docs", None) or ())
    kdir = Path(pack.pack_dir) / "knowledge"
    if kdir.is_dir():
        for p in sorted(kdir.glob("*.md")):
            rel_name = f"knowledge/{p.name}"
            if rel_name not in docs:
                docs.append(rel_name)

    chunks: list[dict[str, Any]] = []
    seen_files: set[Path] = set()
    for rel in docs:
        if len(chunks) >= max_chunks:
            break
        try:
            fpath = _resolve_pack_doc_path(pack, rel)
            if fpath in seen_files:
                continue
            seen_files.add(fpath)
            raw = fpath.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        section_title = fpath.stem
        buf: list[str] = []
        buf_len = 0

        def _flush(section_title: str, fpath=fpath, rel=rel) -> None:
            nonlocal buf, buf_len
            text = "\n".join(buf).strip()
            if text and len(chunks) < max_chunks:
                chunks.append(
                    {
                        "id": f"doc:{fpath.name}:{len(chunks) + 1}",
                        "title": section_title[:160],
                        "content": text[: chunk_chars + 160],
                        "ref": rel,
                    }
                )
            buf = []
            buf_len = 0

        for line in raw.splitlines():
            m = _HEADING_RE.match(line.strip())
            if m:
                if buf:
                    _flush(section_title)
                section_title = f"{fpath.stem} · {m.group(2).strip()}"
                continue
            stripped = line.strip()
            if not stripped:
                if buf_len >= chunk_chars // 2:
                    _flush(section_title)
                continue
            buf.append(stripped)
            buf_len += len(stripped) + 1
            if buf_len >= chunk_chars:
                _flush(section_title)
        if buf:
            _flush(section_title)
    return chunks


def _safe_api_matches(pack: ProjectPackConfig | None, query: str, limit: int = 6) -> list[dict[str, Any]]:
    if pack is None:
        return []
    try:
        from app.qa_agent.react_agent import _search_catalog, load_pack_api_catalog

        catalog = load_pack_api_catalog(pack)
        return _search_catalog(catalog, query, limit=limit) if catalog else []
    except Exception:
        return []


def retrieve_test_knowledge(
    db: Session | None,
    *,
    project_id: int,
    pack: ProjectPackConfig | None,
    query: str,
    top_k: int = 8,
) -> dict[str, Any]:
    """Unified ranked retrieval across Pack rules/docs, RAG, Wiki, Flywheel, and Defect guards."""
    pack_slug = pack.slug if pack is not None else ""
    terms = _tokenize_query(query)
    items: list[dict[str, Any]] = []
    stats = {
        "pack_rules": 0,
        "flywheel_rules": 0,
        "doc_chunks": 0,
        "rag_chunks": 0,
        "wiki_pages": 0,
        "defect_guards": 0,
        "endpoints": 0,
    }

    # 1. Effective rules (Flywheel + Approved Heals + Pack baseline)
    effective_rules = load_effective_knowledge_rules(
        db, project_id=project_id, pack_slug=pack_slug, pack=pack, max_rules=50
    )
    for r in effective_rules:
        src = str(r.get("source") or "pack_baseline")
        base_score = _score_text(terms, str(r.get("title") or ""), str(r.get("detail") or ""))
        if not terms:
            base_score = 1.0
        if base_score <= 0:
            continue
        boost = 1.35 if src in ("feedback_flywheel", "approved_heal", "manual_rule", "onboarding_review") else 1.05
        if src == "pack_baseline":
            stats["pack_rules"] += 1
        else:
            stats["flywheel_rules"] += 1
        items.append(
            {
                "id": str(r.get("id") or ""),
                "title": str(r.get("title") or "")[:180],
                "snippet": str(r.get("detail") or "")[:360],
                "source": src,
                "score": round(base_score * boost, 3),
                "ref": pack_slug,
            }
        )

    # 2. Pack Markdown doc semantic chunks
    if pack is not None:
        for ch in chunk_pack_knowledge_docs(pack, max_chunks=80):
            sc = _score_text(terms, ch["title"], ch["content"])
            if sc <= 0:
                continue
            stats["doc_chunks"] += 1
            items.append(
                {
                    "id": ch["id"],
                    "title": ch["title"],
                    "snippet": ch["content"][:360],
                    "source": "doc_chunk",
                    "score": sc,
                    "ref": ch["ref"],
                }
            )

    # 3. Platform Hybrid RAG (`services/knowledge`)
    if db is not None and query.strip():
        try:
            from app.services.knowledge import search_service

            hits = search_service.hybrid_search(db, project_id=project_id, query=query, top_k=top_k)
            for h in hits:
                stats["rag_chunks"] += 1
                items.append(
                    {
                        "id": f"rag:{h.chunk_id}",
                        "title": str(h.title or h.source_name)[:180],
                        "snippet": str(h.snippet or "")[:360],
                        "source": "rag_chunk",
                        "score": round(max(1.5, float(h.score or 0.0) * 80.0), 3),
                        "ref": str(h.source_name or f"source:{h.source_id}"),
                    }
                )
        except Exception as exc:
            logging.getLogger(__name__).debug("Knowledge source unavailable: %s", type(exc).__name__)

    # 4. Platform LLM-Wiki pages (optional table)
    if db is not None and terms:
        try:
            from app.models.wiki import WikiPage

            rows = list(
                db.execute(
                    select(WikiPage)
                    .where(WikiPage.project_id == int(project_id))
                    .limit(40)
                ).scalars().all()
            )
            for wp in rows:
                wtitle = str(getattr(wp, "title", "") or getattr(wp, "slug", "") or "")
                wbody = str(getattr(wp, "content_md", "") or getattr(wp, "content", "") or getattr(wp, "summary", "") or "")
                sc = _score_text(terms, wtitle, wbody)
                if sc <= 0:
                    continue
                stats["wiki_pages"] += 1
                items.append(
                    {
                        "id": f"wiki:{wp.id}",
                        "title": wtitle[:180],
                        "snippet": wbody[:360],
                        "source": "wiki_page",
                        "score": sc,
                        "ref": str(getattr(wp, "slug", "") or f"wiki:{wp.id}"),
                    }
                )
        except Exception as exc:
            logging.getLogger(__name__).debug("Knowledge source unavailable: %s", type(exc).__name__)

    # 5. Historical Defect Ledger regression guards (ignore ENV_BLOCKED)
    if db is not None and terms:
        try:
            d_stmt = select(QaDefectLedger).where(
                QaDefectLedger.project_id == int(project_id),
                QaDefectLedger.status != "ENV_BLOCKED",
            )
            if pack_slug:
                d_stmt = d_stmt.where(QaDefectLedger.pack_slug == pack_slug)
            for drow in db.execute(d_stmt.limit(40)).scalars().all():
                sc = _score_text(terms, str(drow.title or ""), str(drow.root_cause or ""))
                if sc <= 0:
                    continue
                stats["defect_guards"] += 1
                items.append(
                    {
                        "id": f"defect:{drow.fingerprint[:12]}",
                        "title": f"[历史缺陷·{drow.severity}] {drow.title}"[:180],
                        "snippet": str(drow.root_cause or drow.fix_suggestion or "")[:320],
                        "source": "defect_guard",
                        "score": round(sc * 1.15, 3),
                        "ref": drow.fingerprint,
                    }
                )
        except Exception as exc:
            logging.getLogger(__name__).debug("Knowledge source unavailable: %s", type(exc).__name__)

    items.sort(key=lambda x: (-float(x["score"]), x["id"]))
    deduped: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for it in items:
        key = " ".join(str(it["title"]).lower().split())
        if key in seen_titles:
            continue
        seen_titles.add(key)
        deduped.append(it)
        if len(deduped) >= max(1, min(top_k, 20)):
            break

    matched_endpoints = _safe_api_matches(pack, query, limit=6)
    stats["endpoints"] = len(matched_endpoints)
    approved_selectors = load_approved_selector_overrides(db, project_id=project_id, pack_slug=pack_slug)
    return {
        "query": query,
        "pack_slug": pack_slug,
        "items": deduped,
        "matched_endpoints": matched_endpoints,
        "approved_selectors": approved_selectors,
        "stats": stats,
    }


def create_custom_knowledge_rule(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    title: str,
    detail: str = "",
    redline: bool = False,
    applied_by: str = "qa-engineer",
) -> dict[str, Any]:
    """Create a user-managed rule persisted in `QaKnowledgeFeedbackLog` (never mutates tracked packs)."""
    slug = (pack_slug or "").strip()
    clean_title = (title or "").strip()[:240]
    if not slug or not clean_title:
        raise APIException(code=400, msg="RULE_FIELDS_REQUIRED: pack_slug 与 title 不能为空", http_status=400)
    clean_detail = (detail or clean_title).strip()[:1000]
    row = QaKnowledgeFeedbackLog(
        project_id=int(project_id),
        version_id=None,
        session_id=f"manual:{slug}",
        item_type="rule",
        title=clean_title,
        payload_json={
            "pack_slug": slug,
            "source": "manual_rule",
            "detail": clean_detail,
            "redline": bool(redline),
        },
        applied_by=(applied_by or "qa-engineer")[:120],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "id": str(row.id),
        "pack_slug": slug,
        "item_type": row.item_type,
        "title": row.title,
        "detail": clean_detail,
        "redline": bool(redline),
        "source": "manual_rule",
        "applied_by": row.applied_by,
        "applied_at": row.applied_at.isoformat() if row.applied_at else None,
    }


def delete_custom_knowledge_rule(db: Session, *, project_id: int, rule_id: str) -> dict[str, Any]:
    """Delete a persisted rule/feedback record scoped to `project_id`."""
    clean_id = (rule_id or "").strip()
    if clean_id.startswith("fb-"):
        clean_id = clean_id[3:]
    row = db.execute(
        select(QaKnowledgeFeedbackLog).where(
            QaKnowledgeFeedbackLog.id == clean_id,
            QaKnowledgeFeedbackLog.project_id == int(project_id),
        )
    ).scalar_one_or_none()
    if row is None:
        raise APIException(code=404, msg=f"RULE_NOT_FOUND: 未找到规则 {rule_id}", http_status=404)
    db.delete(row)
    db.commit()
    return {"deleted": True, "id": clean_id}


def preview_pack_doc(pack: ProjectPackConfig, *, doc_path: str, max_chars: int = 24000) -> dict[str, Any]:
    """Safely return Markdown/text content for a declared Pack knowledge doc."""
    fpath = _resolve_pack_doc_path(pack, doc_path)
    raw = fpath.read_text(encoding="utf-8", errors="ignore")
    truncated = len(raw) > max_chars
    return {
        "path": doc_path,
        "title": fpath.name,
        "content": raw[:max_chars],
        "truncated": truncated,
        "char_count": len(raw),
    }


def update_defect_ledger_status(
    db: Session,
    *,
    project_id: int,
    fingerprint: str,
    status: str,
    pack_slug: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Update a defect ledger entry's status (`OPEN` / `VERIFIED_FIXED` / `WAIVED` / `ENV_BLOCKED`)."""
    norm_status = (status or "").strip().upper()
    if norm_status not in _ALLOWED_DEFECT_STATUSES:
        raise APIException(code=400, msg=f"INVALID_DEFECT_STATUS: {norm_status}", http_status=400)
    fp = (fingerprint or "").strip().lower()
    query = select(QaDefectLedger).where(
        QaDefectLedger.fingerprint == fp, QaDefectLedger.project_id == int(project_id)
    )
    if pack_slug:
        query = query.where(QaDefectLedger.pack_slug == pack_slug)
    matches = db.scalars(query.limit(2)).all()
    if len(matches) > 1:
        raise APIException(code=409, msg="PACK_REQUIRED: 请选择缺陷所属配置包", http_status=409)
    row = matches[0] if matches else None
    if row is None:
        raise APIException(code=404, msg=f"DEFECT_NOT_FOUND: 未找到缺陷 {fp}", http_status=404)
    row.status = norm_status
    if note.strip():
        row.fix_suggestion = f"{row.fix_suggestion} | 人工备注：{note.strip()[:240]}".strip(" |")
    db.commit()
    db.refresh(row)
    return {
        "fingerprint": row.fingerprint,
        "title": row.title,
        "severity": row.severity,
        "status": row.status,
        "pack_slug": row.pack_slug,
    }


def inherit_default_ai_provider(db: Session, *, project_id: int) -> dict[str, Any]:
    """Use an existing provider or an explicitly shared platform default."""
    import os
    from app.models.ai_provider import AiProvider
    from app.services.ai_config_service import ai_config_service

    existing = db.execute(
        select(AiProvider)
        .where(AiProvider.project_id == int(project_id), AiProvider.enabled == True)  # noqa: E712
        .order_by(AiProvider.is_default.desc(), AiProvider.id.desc())
    ).scalars().first()
    if existing is not None:
        conn = ai_config_service.test_connection(db, int(project_id), existing.id)
        return {
            "id": existing.id,
            "name": existing.name,
            "provider_type": existing.provider_type,
            "default_model": existing.default_model,
            "already_configured": True,
            "inherited": False,
            "connectivity": conn,
        }

    source_id = os.getenv("AIQE_SHARED_PROVIDER_ID", "").strip()
    src = db.scalar(
        select(AiProvider).where(AiProvider.id == int(source_id), AiProvider.enabled.is_(True))
    ) if source_id.isdecimal() else None
    if src is None:
        raise APIException(
            code=404,
            msg="NO_DEFAULT_AI_PROVIDER: 平台未指定可共享的 AI 模型，请在当前项目配置模型或联系管理员",
            http_status=404,
        )

    cloned = AiProvider(
        project_id=int(project_id),
        name=src.name,
        provider_type=src.provider_type,
        api_base_url=src.api_base_url,
        api_key_encrypted=src.api_key_encrypted,
        models=src.models,
        default_model=src.default_model,
        is_default=True,
        enabled=True,
    )
    db.add(cloned)
    db.commit()
    db.refresh(cloned)
    conn = ai_config_service.test_connection(db, int(project_id), cloned.id)
    return {
        "id": cloned.id,
        "name": cloned.name,
        "provider_type": cloned.provider_type,
        "default_model": cloned.default_model,
        "already_configured": False,
        "inherited": True,
        "connectivity": conn,
    }
