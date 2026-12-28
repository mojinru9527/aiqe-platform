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
from app.qa_agent.engine.knowledge_scope import KnowledgeScope, assert_version, metadata, project_evidence
from app.qa_agent.schema import ProjectPackConfig
from app.qa_agent.verification.retrieval import contains, relevant_excerpt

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
        if Path(rel).name == "learned_memory.md":
            continue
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
            for offset in range(0, len(stripped), chunk_chars):
                part = stripped[offset:offset + chunk_chars]
                if buf and buf_len + len(part) > chunk_chars:
                    _flush(section_title)
                buf.append(part)
                buf_len += len(part) + 1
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


def _merge_endpoints(related: list[dict], catalog: list[dict]) -> list[dict]:
    """Count each endpoint once without losing evidence or conflating distinct services."""
    by_route: dict[tuple[str, str], dict[str, dict]] = {}
    for entry in related + catalog:
        route = (str(entry["method"]).upper(), entry["path"])
        by_route.setdefault(route, {})
    for entry in catalog:
        route = (str(entry["method"]).upper(), entry["path"])
        by_route[route].setdefault(entry.get("service") or "", dict(entry))
    for link in related:
        route = (link["method"], link["path"])
        services = by_route[route]
        if len(services) > 1:
            # The relationship has no service identity. Keep it in the graph only.
            continue
        if not services:
            services[""] = {"method": route[0], "path": route[1]}
        endpoint = next(iter(services.values()))
        endpoint.setdefault("relation_id", link["relation_id"])
        ids = endpoint.setdefault("relation_ids", [])
        if link["relation_id"] not in ids:
            ids.append(link["relation_id"])
    return [ep for services in by_route.values() for ep in services.values()]


def retrieve_test_knowledge(
    db: Session | None,
    *,
    project_id: int,
    pack: ProjectPackConfig | None,
    query: str,
    top_k: int = 8,
    version_id: str | None = None,
    environment: str = "test",
    tool_limit: int | None = None,
) -> dict[str, Any]:
    """Unified ranked retrieval across Pack rules/docs, RAG, Wiki, Flywheel, and Defect guards."""
    pack_slug = pack.slug if pack is not None else ""
    scope = KnowledgeScope(project_id, pack_slug, version_id, environment)
    if db is not None:
        assert_version(db, project_id, pack_slug, version_id)
    unavailable: list[str] = []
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
        db, project_id=project_id, pack_slug=pack_slug, pack=pack, max_rules=None,
        version_id=version_id, environment=environment
    )
    for r in effective_rules:
        src = str(r.get("source") or "pack_baseline")
        base_score = _score_text(terms, str(r.get("title") or ""), str(r.get("detail") or ""))
        aliases = [r.get("id"), r.get("title"), *(r.get("aliases") or [])]
        exact = any(isinstance(k, str) and len(k) >= 2 and contains(query, k) for k in aliases)
        if exact:
            base_score += 100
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
                "snippet": relevant_excerpt(r.get("detail", ""), terms, 360) or str(r.get("detail") or "")[:360],
                "authority": r.get("authority", "reference"), "exact": exact,
                "source_digest": r.get("source_digest"),
                "source": src,
                "score": round(base_score * boost, 3),
                "ref": pack_slug,
            }
        )

    # 2. Pack Markdown doc semantic chunks
    if pack is not None:
        for ch in chunk_pack_knowledge_docs(pack, max_chunks=2**31):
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

    paths: list[dict[str, Any]] = []
    source_ids: set[int] = set()
    # 3. Approved graph, scoped hybrid retrieval and project documents
    if db is not None and query.strip():
        try:
            from app.services.knowledge import search_service

            source_ids = scope.sources(db)
            for edge in scope.graph(db, source_ids):
                title = f"{edge['from']} → {edge['to']}"
                sc = _score_text(terms, title, f"{edge['description']} {edge['relation']}")
                if sc > 0:
                    paths.append({**edge, "score": sc})
                    items.append({"id": f"relation:{edge['id']}", "title": title, "source": "approved_relation",
                                  "snippet": f"{edge['relation']} · {edge['description']}", "score": sc + 12,
                                  "ref": edge["source_id"], "edge_id": edge["id"]})
            remaining = max(0, tool_limit - sum(bool(i.get("exact")) for i in items)) if tool_limit else top_k
            hits = search_service.hybrid_search(db, project_id=project_id, query=query, top_k=remaining,
                                                source_ids=source_ids) if remaining else []
            for h in hits[:remaining]:
                if h.source_id not in source_ids:
                    continue
                stats["rag_chunks"] += 1
                items.append(
                    {
                        "id": f"rag:{h.chunk_id}", "chunk_id": h.chunk_id, "source_id": h.source_id,
                        "title": str(h.title or h.source_name)[:180],
                        "snippet": str(h.snippet or "")[:360],
                        "source": "rag_chunk",
                        "score": round(max(1.5, min(10.0, float(h.score or 0.0) * 80.0)), 3),
                        "ref": str(h.source_name or f"source:{h.source_id}"),
                    }
                )
        except Exception as exc:
            logging.getLogger(__name__).debug("Knowledge source unavailable: %s", type(exc).__name__)

    if db is not None and terms and pack is not None:
        try:
            for hit in project_evidence(db, scope, terms, pack.sources.lanhu_project):
                items.append({**hit, "score": _score_text(terms, hit["title"], hit["snippet"])})
        except Exception as exc:
            unavailable.append("requirements")
            logging.getLogger(__name__).debug("Requirements unavailable: %s", type(exc).__name__)

    # 4. Platform LLM-Wiki pages (optional table)
    if db is not None and terms:
        try:
            from app.models.wiki import WikiPage

            rows = list(
                db.execute(
                    select(WikiPage)
                    .where(WikiPage.project_id == int(project_id), WikiPage.review_status == "approved")
                ).scalars().all()
            )
            for wp in rows:
                if not scope.allows(metadata(wp.frontmatter_json)):
                    continue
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
            for drow in db.scalars(d_stmt):
                if drow.last_version_id and drow.last_version_id != version_id:
                    continue
                sc = _score_text(terms, str(drow.title or ""), str(drow.root_cause or ""))
                if sc <= 0:
                    continue
                stats["defect_guards"] += 1
                items.append(
                    {
                        "id": f"defect:{drow.fingerprint[:12]}",
                        "title": f"[历史缺陷·{drow.severity}] {drow.title}"[:180],
                        "snippet": str(drow.root_cause or drow.fix_suggestion or "")[:320],
                        "source": "defect_guard", "authority": "lead",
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
        key = it["id"] if it["source"] == "rag_chunk" else " ".join(str(it["title"]).lower().split())
        if key in seen_titles:
            continue
        seen_titles.add(key)
        deduped.append(it)
        if len(deduped) >= max(1, min(top_k, 20)):
            break

    matched_endpoints = _safe_api_matches(pack, query, limit=6)
    paths.sort(key=lambda edge: (-edge["score"], edge["id"]))
    related = []
    for edge in paths[:top_k]:
        for side in ("from", "to"):
            if edge[f"{side}_type"] == "api" and (m := re.fullmatch(r"(GET|HEAD) (/[^\s]*)", edge[side])):
                related.append({"method": m.group(1), "path": m.group(2), "relation_id": edge["id"]})
    matched_endpoints = _merge_endpoints(related, matched_endpoints)
    stats["relations"] = len(paths)
    stats["endpoints"] = len(matched_endpoints)
    approved_selectors = load_approved_selector_overrides(db, project_id=project_id, pack_slug=pack_slug,
                                                          version_id=version_id, environment=environment)
    return {
        "query": query,
        "pack_slug": pack_slug,
        "items": deduped,
        "version_id": version_id, "environment": environment,
        "relations": paths[:top_k], "unavailable_sources": unavailable,
        "groups": {source: [i for i in items if i["source"] == source][:top_k]
                   for source in ("requirement", "lanhu", "doc_chunk", "rag_chunk")},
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
    version_id: str | None = None,
    environment: str = "test",
) -> dict[str, Any]:
    """Create a user-managed rule persisted in `QaKnowledgeFeedbackLog` (never mutates tracked packs)."""
    slug = (pack_slug or "").strip()
    from app.aiqe.services.evidence_redactor import redact_text
    from app.qa_agent.business.learning import learn_from_documents

    clean_title = redact_text(title or "").strip()[:240]
    if not slug or not clean_title:
        raise APIException(code=400, msg="RULE_FIELDS_REQUIRED: pack_slug 与 title 不能为空", http_status=400)
    assert_version(db, project_id, slug, version_id)
    clean_detail = redact_text(detail or clean_title).strip()[:1000]
    scope = KnowledgeScope(project_id, slug, version_id, environment)
    previous = db.scalars(
        select(QaKnowledgeFeedbackLog).filter_by(
            project_id=project_id, version_id=version_id, item_type="rule", title=clean_title
        ).where(QaKnowledgeFeedbackLog.payload_json["pack_slug"].as_string() == slug)
        .order_by(QaKnowledgeFeedbackLog.applied_at.desc(), QaKnowledgeFeedbackLog.id.desc())
    )
    for pre in previous:
        raw = pre.payload_json or {}
        if raw.get("environment", "test") != environment:
            continue
        if (raw.get("source") == "manual_rule" and scope.allows(raw)
                and raw.get("detail") == clean_detail and bool(raw.get("redline")) == redline):
            return {"id": pre.id, "pack_slug": slug, "item_type": pre.item_type, "title": pre.title,
                    "detail": clean_detail, "redline": redline, "source": "manual_rule", "duplicate": True,
                    "applied_by": pre.applied_by, "applied_at": pre.applied_at.isoformat(), "learning": []}
        break
    row = QaKnowledgeFeedbackLog(
        project_id=int(project_id),
        version_id=version_id,
        session_id=f"manual:{slug}"[:80],
        item_type="rule",
        title=clean_title,
        payload_json={
            "pack_slug": slug,
            "source": "manual_rule",
            "environment": environment,
            "detail": clean_detail,
            "redline": bool(redline),
        },
        applied_by=(applied_by or "qa-engineer")[:120],
    )
    db.add(row)
    db.flush()
    changes = learn_from_documents(db, scope, [{"id": row.id, "title": row.title,
                                   "detail": clean_detail}], actor=row.applied_by)
    db.commit()
    db.refresh(row)
    return {
        "id": str(row.id),
        "learning": changes,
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
    if row.item_type != "rule":
        raise APIException(code=409, msg="条目类型不匹配", http_status=409)
    row.payload_json = {**(row.payload_json or {}), "review_status": "revoked"}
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
    if row.business_finding and norm_status not in {"OPEN", "FIXED_PENDING_VERIFY"}:
        raise APIException(code=409, msg="BUSINESS_EVIDENCE_REQUIRED: 业务反例需同条件复测或评审变更依据", http_status=409)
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


def effective_catalog(db: Session, project_id: int, pack_slug: str, version_id: str | None, environment: str) -> list[dict]:
    from app.qa_agent.service import resolve_pack_for_project

    pack = resolve_pack_for_project(db, project_id, pack_slug)
    if not pack:
        raise APIException(code=404, msg="配置包不存在", http_status=404)
    assert_version(db, project_id, pack_slug, version_id)
    return load_effective_knowledge_rules(db, project_id=project_id, pack_slug=pack_slug, pack=pack, max_rules=None,
                                          version_id=version_id, environment=environment)


def revoke_reference(db: Session, *, project_id: int, pack_slug: str, version_id: str | None, environment: str,
                     rule_id: str, actor: str) -> dict:
    rules = effective_catalog(db, project_id, pack_slug, version_id, environment)
    rule = next((r for r in rules if r["id"] == rule_id), None)
    if not rule or rule.get("source") == "approved_heal":
        raise APIException(code=404, msg="未找到可撤销的资料", http_status=404)
    db.add(QaKnowledgeFeedbackLog(
        project_id=project_id, version_id=version_id, session_id=f"revoke:{pack_slug}"[:80],
        item_type="rule", title=rule["title"], applied_by=actor,
        payload_json={"pack_slug": pack_slug, "review_status": "revoked", "previous_id": rule_id,
                      "source": "manual_rule", "environment": environment},
    ))
    db.flush()
    return {"deleted": True, "id": rule_id}
