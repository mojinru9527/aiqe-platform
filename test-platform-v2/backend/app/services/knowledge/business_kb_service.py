"""Unified Business Knowledge Service (KB vNext for Natural-Language Testing).

Builds structured, searchable business knowledge on top of the existing
`KnowledgeSource` / `KnowledgeChunk` / `KnowledgeEntity` storage without
breaking existing migrations:
  - Structured business cards: `domain_glossary`, `page_spec`, `user_journey`, `business_rule`
  - Project Pack -> Platform KB sync (`knowledge/*.md`, `sources.yaml`, `api_catalog.json`, `suites/*.yaml`)
  - Local XMind test-case directory scanner & filtered importer (supports XMind Zen JSON & legacy XML)
"""
from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.knowledge import KnowledgeEntity, KnowledgeRelation, KnowledgeSource
from app.services.knowledge import chunk_service
from app.services.knowledge.sanitize import sanitize
from app.services.knowledge.source_service import record_source

logger = logging.getLogger("knowledge.business_kb")

BUSINESS_CARD_TYPES = frozenset({"domain_glossary", "page_spec", "user_journey", "business_rule"})

# Optional default XMind relevance filters (empty by default so any business domain works out-of-the-box;
# callers or private Project Packs can pass domain-specific include/exclude keywords).
DEFAULT_XMIND_INCLUDE_KEYWORDS: tuple[str, ...] = ()
DEFAULT_XMIND_EXCLUDE_KEYWORDS: tuple[str, ...] = (
    "中心主题",
)


def _extract_xmind_topics_from_json(node: dict[str, Any], prefix: list[str], out: list[str], max_lines: int) -> None:
    if len(out) >= max_lines:
        return
    if len(prefix) > 100:
        raise ValueError("XMind 主题嵌套过深")
    title = str(node.get("title") or "").strip().replace("\n", " ")
    path = [*prefix, title] if title else prefix
    children = ((node.get("children") or {}).get("attached")) or []
    if not children:
        if path:
            out.append(" -> ".join(path)[:4000])
        return
    for child in children:
        if isinstance(child, dict):
            _extract_xmind_topics_from_json(child, path, out, max_lines)
            if len(out) >= max_lines:
                break


def _extract_xmind_topics_from_xml(elem: ET.Element, prefix: list[str], out: list[str], max_lines: int) -> None:
    if len(out) >= max_lines:
        return
    if len(prefix) > 100:
        raise ValueError("XMind 主题嵌套过深")
    title_el = elem.find("{*}title")
    title = (title_el.text or "").strip().replace("\n", " ") if title_el is not None else ""
    path = [*prefix, title] if title else prefix
    child_topics: list[ET.Element] = []
    for children_el in elem.findall("{*}children"):
        for topics_el in children_el.findall("{*}topics"):
            child_topics.extend(topics_el.findall("{*}topic"))
    if not child_topics:
        if path:
            out.append(" -> ".join(path)[:4000])
        return
    for child in child_topics:
        _extract_xmind_topics_from_xml(child, path, out, max_lines)
        if len(out) >= max_lines:
            break


def parse_xmind_file(file_path: Path, *, max_lines: int = 350, stream: BinaryIO | None = None) -> dict[str, Any]:
    """Parse an .xmind file (Zen content.json or legacy content.xml) into structured test paths."""
    root_title = file_path.stem
    lines: list[str] = []
    with zipfile.ZipFile(stream if stream is not None else file_path) as zf:
        names = set(zf.namelist())
        if stream is not None:
            for entry in ("content.json", "content.xml"):
                if entry in names and zf.getinfo(entry).file_size > 8 * 1024 * 1024:
                    raise ValueError("XMind 解压后内容过大")
        if "content.json" in names:
            sheets = json.loads(zf.read("content.json").decode("utf-8", errors="ignore"))
            if isinstance(sheets, list):
                for sheet in sheets:
                    rt = sheet.get("rootTopic") if isinstance(sheet, dict) else None
                    if isinstance(rt, dict):
                        if rt.get("title") and root_title == file_path.stem:
                            root_title = str(rt["title"]).strip()
                        _extract_xmind_topics_from_json(rt, [], lines, max_lines)
        elif "content.xml" in names:
            xml_root = ET.fromstring(zf.read("content.xml"))
            for topic in xml_root.findall(".//{*}sheet/{*}topic"):
                t_el = topic.find("{*}title")
                if t_el is not None and t_el.text and root_title == file_path.stem:
                    root_title = t_el.text.strip()
                _extract_xmind_topics_from_xml(topic, [], lines, max_lines)
    deduped = list(dict.fromkeys(line for line in lines if len(line) >= 4))
    return {
        "file_name": file_path.name,
        "root_title": root_title,
        "path_count": len(deduped),
        "lines": deduped,
    }


def is_xmind_relevant(
    file_name: str,
    root_title: str = "",
    *,
    include_keywords: tuple[str, ...] = DEFAULT_XMIND_INCLUDE_KEYWORDS,
    exclude_keywords: tuple[str, ...] = DEFAULT_XMIND_EXCLUDE_KEYWORDS,
) -> tuple[bool, str]:
    """Determine whether an .xmind file belongs to the target sports project."""
    fname_low = file_name.lower()
    hay = f"{file_name} {root_title}".lower()
    for ex in exclude_keywords:
        ex_low = ex.lower()
        # Only match generic placeholder "中心主题" against file_name, not default rootTopic titles
        if ex_low == "中心主题":
            if ex_low in fname_low:
                return False, f"命中排除词: {ex}"
        elif ex_low in hay:
            return False, f"命中排除词: {ex}"
    if not include_keywords:
        return True, "未配置业务过滤白名单，默认纳入"
    for inc in include_keywords:
        if inc.lower() in hay:
            return True, f"命中业务关键词: {inc}"
    return False, "未命中目标业务关键词"


def _ensure_entity(
    db: Session,
    project_id: int,
    *,
    entity_type: str,
    entity_key: str,
    name: str,
    description: str = "",
    source_id: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> KnowledgeEntity:
    ekey = entity_key[:160]
    row = db.scalar(
        select(KnowledgeEntity).where(
            KnowledgeEntity.project_id == project_id,
            KnowledgeEntity.entity_key == ekey,
        )
    )
    meta_str = json.dumps(metadata or {}, ensure_ascii=False)
    if row is None:
        row = KnowledgeEntity(
            project_id=project_id,
            entity_type=entity_type,
            entity_key=ekey,
            name=name[:160],
            description=description[:1200],
            source_id=source_id,
            confidence=1.0,
            review_status="approved",
            metadata_json=meta_str,
        )
        db.add(row)
        db.flush()
    else:
        if description:
            row.description = description[:1200]
        if source_id is not None:
            row.source_id = source_id
        row.metadata_json = meta_str
        row.updated_at = datetime.now()
    return row


def _ensure_relation(
    db: Session,
    project_id: int,
    *,
    from_entity_id: int,
    relation_type: str,
    to_entity_id: int,
    confidence: float = 0.9,
) -> bool:
    exists = db.scalar(
        select(KnowledgeRelation.id).where(
            KnowledgeRelation.project_id == project_id,
            KnowledgeRelation.from_entity_id == from_entity_id,
            KnowledgeRelation.relation_type == relation_type,
            KnowledgeRelation.to_entity_id == to_entity_id,
        )
    )
    if exists is not None:
        return False
    db.add(
        KnowledgeRelation(
            project_id=project_id,
            from_entity_id=from_entity_id,
            relation_type=relation_type,
            to_entity_id=to_entity_id,
            confidence=confidence,
            evidence_chunk_ids="[]",
        )
    )
    return True


def _record_business_source(
    db: Session,
    *,
    project_id: int,
    source_type: str,
    title: str,
    source_ref: str,
    raw_content: str,
    para_category: str = "resource",
    metadata: dict[str, Any] | None = None,
    module_name: str | None = None,
) -> KnowledgeSource | None:
    src = record_source(
        db,
        project_id=project_id,
        source_type=source_type,
        source_id=None,
        title=title,
        source_ref=source_ref,
        raw_content=raw_content,
        metadata=metadata,
    )
    if src is not None:
        src.para_category = para_category
        if module_name:
            src.module_name = module_name
    return src


def _store_xmind(
    db: Session, project_id: int, xfile: Path, parsed: dict[str, Any], *, source_ref: str
) -> tuple[int | None, int]:
    raw_md = sanitize(
        f"# XMind 业务测试点：{xfile.stem}\n"
        f"根主题：{parsed['root_title']}\n"
        f"测试路径数：{parsed['path_count']}\n\n"
        + "\n".join(f"- {ln}" for ln in parsed["lines"])
    )
    src = _record_business_source(
        db,
        project_id=project_id,
        source_type="xmind_case",
        title=f"XMind 用例知识：{xfile.stem}",
        source_ref=source_ref,
        raw_content=raw_md[:20000],
        para_category="resource",
        metadata={"file_name": xfile.name, "root_title": parsed["root_title"], "path_count": parsed["path_count"]},
        module_name=xfile.stem,
    )
    if src is not None:
        parts = chunk_service.slice_text(raw_md)
        chunks = [
            {"chunk_type": "xmind_case", "title": f"{xfile.stem} #{idx + 1}", "content": part, "tags": ["xmind", xfile.stem]}
            for idx, part in enumerate(parts)
        ]
        chunk_service.make_chunks(db, src, chunks)
        return src.id, len(chunks)
    return None, 0


def import_xmind_upload(
    db: Session, project_id: int, filename: str, stream: BinaryIO
) -> dict[str, Any]:
    # Only use the basename as display metadata. Never extract or write user paths.
    name = Path(filename.replace("\\", "/")).name.strip()
    xfile = Path(name)
    if xfile.suffix.lower() != ".xmind" or len(name) > 160:
        raise ValueError("请选择文件名不超过 160 个字符的 .xmind 文件")
    try:
        parsed = parse_xmind_file(xfile, stream=stream)
    except (zipfile.BadZipFile, ET.ParseError, ValueError, RuntimeError, AttributeError,
            TypeError, OSError, EOFError, zlib.error) as exc:
        raise ValueError("无法解析 XMind，请检查文件是否损坏、加密或内容过大") from exc
    if not parsed["path_count"]:
        raise ValueError("XMind 文件中没有可导入的测试路径")
    ok, reason = is_xmind_relevant(name, parsed["root_title"])
    if not ok:
        raise ValueError(f"未通过业务筛选：{reason}")
    source_id, count = _store_xmind(db, project_id, xfile, parsed, source_ref=f"upload:{name}")
    return {"file_name": name, "source_id": source_id, "path_count": parsed["path_count"],
            "total_chunks": count, "deduplicated": source_id is None}


def import_xmind_directory(
    db: Session,
    project_id: int,
    directory_path: str,
    *,
    include_keywords: list[str] | None = None,
    exclude_keywords: list[str] | None = None,
    dry_run: bool = False,
    max_files: int = 30,
) -> dict[str, Any]:
    """Scan a local directory of .xmind files, filter to target project, and ingest into KB."""
    root = Path(directory_path)
    if not root.is_dir():
        raise ValueError(f"XMind 目录不存在: {directory_path}")

    inc = tuple(include_keywords) if include_keywords else DEFAULT_XMIND_INCLUDE_KEYWORDS
    exc = tuple(exclude_keywords) if exclude_keywords else DEFAULT_XMIND_EXCLUDE_KEYWORDS

    matched: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    imported_sources = 0
    total_chunks = 0

    for xfile in sorted(root.glob("*.xmind")):
        try:
            parsed = parse_xmind_file(xfile)
        except Exception as err:
            skipped.append({"file_name": xfile.name, "reason": f"解析失败: {type(err).__name__}"})
            continue
        ok, reason = is_xmind_relevant(xfile.name, parsed["root_title"], include_keywords=inc, exclude_keywords=exc)
        if not ok or parsed["path_count"] == 0:
            skipped.append({"file_name": xfile.name, "root_title": parsed["root_title"], "reason": reason})
            continue
        if len(matched) >= max_files:
            skipped.append({"file_name": xfile.name, "reason": "超过单次导入文件上限"})
            continue

        item_summary = {
            "file_name": xfile.name,
            "root_title": parsed["root_title"],
            "path_count": parsed["path_count"],
            "match_reason": reason,
        }
        matched.append(item_summary)

        if not dry_run:
            source_id, count = _store_xmind(db, project_id, xfile, parsed, source_ref=str(xfile))
            if source_id is not None:
                imported_sources += 1
                total_chunks += count

    if not dry_run and imported_sources > 0:
        db.flush()

    return {
        "directory": str(root),
        "dry_run": dry_run,
        "matched_count": len(matched),
        "skipped_count": len(skipped),
        "imported_sources": imported_sources,
        "total_chunks": total_chunks,
        "matched": matched,
        "skipped": skipped[:50],
    }


def upsert_business_card(
    db: Session,
    project_id: int,
    *,
    card_type: str,
    title: str,
    content: str,
    module_name: str = "",
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create or update a structured business knowledge card (glossary/page_spec/user_journey/business_rule)."""
    ctype = (card_type or "").strip().lower()
    if ctype not in BUSINESS_CARD_TYPES:
        raise ValueError(f"card_type 必须为 {sorted(BUSINESS_CARD_TYPES)} 之一")
    clean_title = (title or "").strip()
    clean_content = sanitize((content or "").strip())
    if not clean_title or not clean_content:
        raise ValueError("标题与内容不能为空")

    meta = dict(metadata or {})
    meta["card_type"] = ctype
    meta["tags"] = list(tags or [])

    source_ref = f"business-card://{ctype}/{clean_title}"
    prev_sources = list(
        db.scalars(
            select(KnowledgeSource).where(
                KnowledgeSource.project_id == project_id,
                KnowledgeSource.source_type == ctype,
                KnowledgeSource.source_ref == source_ref,
                KnowledgeSource.is_deleted.is_(False),
                KnowledgeSource.status.notin_(("superseded", "deprecated")),
            )
        ).all()
    )

    src = _record_business_source(
        db,
        project_id=project_id,
        source_type=ctype,
        title=clean_title,
        source_ref=source_ref,
        raw_content=clean_content[:20000],
        para_category="area" if ctype in {"page_spec", "user_journey"} else "resource",
        metadata=meta,
        module_name=(module_name or "").strip() or None,
    )
    chunks_created = 0
    if src is not None:
        for old_src in prev_sources:
            if old_src.id != src.id:
                old_src.status = "superseded"
        parts = chunk_service.slice_text(clean_content)
        chunks = [
            {"chunk_type": ctype, "title": f"{clean_title} #{i + 1}", "content": part, "tags": list(tags or [ctype])}
            for i, part in enumerate(parts)
        ]
        chunk_service.make_chunks(db, src, chunks)
        chunks_created = len(chunks)

        # Also keep a lightweight entity record for structured lookups
        ekey = f"{ctype}:{clean_title.lower()[:80]}"
        entity = db.scalar(
            select(KnowledgeEntity).where(
                KnowledgeEntity.project_id == project_id,
                KnowledgeEntity.entity_key == ekey,
            )
        )
        if entity is None:
            entity = KnowledgeEntity(
                project_id=project_id,
                entity_type=ctype,
                entity_key=ekey,
                name=clean_title,
                description=clean_content[:1200],
                source_id=src.id,
                confidence=1.0,
                review_status="approved",
                metadata_json=json.dumps(meta, ensure_ascii=False),
            )
            db.add(entity)
        else:
            entity.description = clean_content[:1200]
            entity.source_id = src.id
            entity.metadata_json = json.dumps(meta, ensure_ascii=False)
            entity.updated_at = datetime.now()
        db.flush()

    return {
        "source_id": src.id if src else None,
        "card_type": ctype,
        "title": clean_title,
        "module_name": module_name,
        "chunks_created": chunks_created,
        "deduplicated": src is None,
    }


def list_business_cards(
    db: Session,
    project_id: int,
    *,
    card_type: str | None = None,
    limit: int = 80,
) -> dict[str, Any]:
    """List structured business knowledge cards and compute NL-testing readiness metrics."""
    tracked_types = list(BUSINESS_CARD_TYPES | {"xmind_case", "pack_doc", "api_catalog", "learned_fact"})
    stmt = (
        select(KnowledgeSource)
        .where(
            KnowledgeSource.project_id == project_id,
            KnowledgeSource.is_deleted.is_(False),
            KnowledgeSource.status.notin_(("superseded", "deprecated")),
            KnowledgeSource.source_type.in_(tracked_types),
        )
        .order_by(KnowledgeSource.updated_at.desc(), KnowledgeSource.id.desc())
    )
    if card_type:
        stmt = stmt.where(KnowledgeSource.source_type == card_type.strip().lower())
    rows = list(db.scalars(stmt.limit(max(1, min(limit, 200)))).all())

    counts_raw = db.execute(
        select(KnowledgeSource.source_type, func.count(KnowledgeSource.id))
        .where(
            KnowledgeSource.project_id == project_id,
            KnowledgeSource.is_deleted.is_(False),
            KnowledgeSource.status.notin_(("superseded", "deprecated")),
            KnowledgeSource.source_type.in_(tracked_types),
        )
        .group_by(KnowledgeSource.source_type)
    ).all()
    counts = {str(st): int(cnt) for st, cnt in counts_raw}

    # Compute a clear NL-testing KB readiness score (0-100) across 5 pillars
    pillars = {
        "domain_glossary": counts.get("domain_glossary", 0) > 0,
        "page_spec": counts.get("page_spec", 0) > 0,
        "user_journey": counts.get("user_journey", 0) > 0,
        "business_rule_or_pack": (counts.get("business_rule", 0) + counts.get("pack_doc", 0)) > 0,
        "api_or_xmind": (counts.get("api_catalog", 0) + counts.get("xmind_case", 0)) > 0,
    }
    readiness_score = round(sum(pillars.values()) / len(pillars) * 100)

    items = []
    for r in rows:
        try:
            meta = json.loads(r.metadata_json or "{}")
        except Exception:
            meta = {}
        items.append(
            {
                "id": r.id,
                "card_type": r.source_type,
                "title": r.title,
                "module_name": r.module_name or "",
                "source_ref": r.source_ref or "",
                "excerpt": (r.raw_content or "")[:360],
                "tags": meta.get("tags") or [],
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
        )

    return {
        "items": items,
        "counts": counts,
        "pillars": pillars,
        "readiness_score": readiness_score,
    }


def sync_pack_to_knowledge_base(
    db: Session,
    project_id: int,
    pack_slug: str,
    *,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Sync a Project Pack (knowledge/*.md, business_rules, api_catalog.json, suites) into unified KB."""
    from app.qa_agent.service import resolve_pack_for_project
    from app.qa_agent.react_agent import load_pack_api_catalog

    pack = resolve_pack_for_project(db, project_id, pack_slug, packs_root=packs_root)
    if pack is None:
        raise FileNotFoundError(f"Pack not found: {pack_slug}")
    synced_sources = 0
    total_chunks = 0

    # 1. Pack markdown knowledge docs
    if pack.pack_dir:
        kdir = Path(pack.pack_dir) / "knowledge"
        if kdir.is_dir():
            for md_file in sorted(kdir.glob("*.md")):
                if md_file.name == "learned_memory.md":
                    continue
                txt = sanitize(md_file.read_text(encoding="utf-8", errors="ignore").strip())
                if not txt:
                    continue
                stype = "learned_fact" if md_file.name == "learned_memory.md" else "pack_doc"
                src = _record_business_source(
                    db,
                    project_id=project_id,
                    source_type=stype,
                    title=f"Pack 知识：{pack.slug}/{md_file.stem}",
                    source_ref=f"pack://{pack.slug}/knowledge/{md_file.name}",
                    raw_content=txt[:20000],
                    para_category="area",
                    metadata={"pack_slug": pack.slug, "file_name": md_file.name},
                    module_name=md_file.stem,
                )
                if src is not None:
                    chunks = [
                        {"chunk_type": stype, "title": f"{md_file.stem} #{i + 1}", "content": p, "tags": [pack.slug, stype]}
                        for i, p in enumerate(chunk_service.slice_text(txt))
                    ]
                    chunk_service.make_chunks(db, src, chunks)
                    synced_sources += 1
                    total_chunks += len(chunks)

    # 2. Pack business rules (sources.yaml)
    if pack.sources.business_rules:
        lines = [
            f"- [{r.get('id', '')}] {r.get('title', '')}：{r.get('detail', '')}"
            for r in pack.sources.business_rules
        ]
        raw_rules = sanitize(f"# {pack.display_name} 业务规则（Oracle）\n\n" + "\n".join(lines))
        src = _record_business_source(
            db,
            project_id=project_id,
            source_type="business_rule",
            title=f"Pack 业务规则：{pack.slug}",
            source_ref=f"pack://{pack.slug}/sources.yaml",
            raw_content=raw_rules[:20000],
            para_category="area",
            metadata={"pack_slug": pack.slug, "rule_count": len(pack.sources.business_rules)},
            module_name="business_rules",
        )
        if src is not None:
            chunks = [
                {"chunk_type": "business_rule", "title": f"业务规则 #{i + 1}", "content": p, "tags": [pack.slug, "oracle"]}
                for i, p in enumerate(chunk_service.slice_text(raw_rules))
            ]
            chunk_service.make_chunks(db, src, chunks)
            synced_sources += 1
            total_chunks += len(chunks)

    # 3. API Catalog grouped by microservice
    catalog = load_pack_api_catalog(pack)
    by_service: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ep in catalog:
        by_service[str(ep.get("service") or "default")].append(ep)
    for svc_name, eps in sorted(by_service.items()):
        ep_lines = [
            f"- {e.get('method', 'GET')} {e.get('path', '')} — {e.get('summary', '')} (readonly={bool(e.get('readonly_hint'))})"
            for e in eps[:180]
        ]
        raw_api = sanitize(f"# 微服务接口目录：{svc_name}（共 {len(eps)} 个接口）\n\n" + "\n".join(ep_lines))
        src = _record_business_source(
            db,
            project_id=project_id,
            source_type="api_catalog",
            title=f"接口目录：{pack.slug}/{svc_name}",
            source_ref=f"pack://{pack.slug}/api_catalog/{svc_name}",
            raw_content=raw_api[:20000],
            para_category="resource",
            metadata={"pack_slug": pack.slug, "service": svc_name, "endpoint_count": len(eps)},
            module_name=svc_name,
        )
        if src is not None:
            chunks = [
                {"chunk_type": "api_schema", "title": f"{svc_name} 接口 #{i + 1}", "content": p, "tags": [pack.slug, svc_name]}
                for i, p in enumerate(chunk_service.slice_text(raw_api))
            ]
            chunk_service.make_chunks(db, src, chunks)
            synced_sources += 1
            total_chunks += len(chunks)

    # 4. Pack declarative suites (*.yaml) summary + API/Suite KnowledgeRelation edges
    suites_synced = 0
    relations_created = 0
    if pack.suites:
        suite_lines = []
        for s in pack.suites.values():
            step_kinds = sorted({st.kind for st in s.steps})
            suite_lines.append(
                f"- `{s.suite_id}` ({s.risk_level} / {s.category}): {s.name} — {s.description[:120]} [steps={len(s.steps)}, kinds={','.join(step_kinds)}]"
            )
        raw_suites = sanitize(f"# {pack.display_name} 声明式测试套件清单（共 {len(pack.suites)} 套）\n\n" + "\n".join(suite_lines))
        src_suites = _record_business_source(
            db,
            project_id=project_id,
            source_type="user_journey",
            title=f"Pack 回归套件索引：{pack.slug}",
            source_ref=f"pack://{pack.slug}/suites",
            raw_content=raw_suites[:20000],
            para_category="area",
            metadata={"pack_slug": pack.slug, "suite_count": len(pack.suites)},
            module_name="suites",
        )
        if src_suites is not None:
            chunks = [
                {"chunk_type": "user_journey", "title": f"套件索引 #{i + 1}", "content": p, "tags": [pack.slug, "suite"]}
                for i, p in enumerate(chunk_service.slice_text(raw_suites))
            ]
            chunk_service.make_chunks(db, src_suites, chunks)
            synced_sources += 1
            total_chunks += len(chunks)
            suites_synced = len(pack.suites)

        # Build lightweight Suite -> API/Service KnowledgeRelation edges
        svc_entities = {
            svc_name: _ensure_entity(
                db,
                project_id,
                entity_type="service",
                entity_key=f"service:{pack.slug}:{svc_name}",
                name=svc_name,
                description=f"微服务 {svc_name}（{len(eps)} 个接口）",
            )
            for svc_name, eps in by_service.items()
        }
        for s in pack.suites.values():
            s_ent = _ensure_entity(
                db,
                project_id,
                entity_type="user_journey",
                entity_key=f"suite:{pack.slug}:{s.suite_id}",
                name=s.name,
                description=s.description[:400],
                source_id=src_suites.id if src_suites else None,
            )
            urls_blob = " ".join(str(st.url or "") for st in s.steps).lower()
            for svc_name, svc_ent in svc_entities.items():
                if svc_name.lower() in urls_blob:
                    if _ensure_relation(
                        db,
                        project_id,
                        from_entity_id=s_ent.id,
                        relation_type="covers",
                        to_entity_id=svc_ent.id,
                    ):
                        relations_created += 1

    if synced_sources > 0 or relations_created > 0:
        db.flush()

    return {
        "pack_slug": pack.slug,
        "synced_sources": synced_sources,
        "total_chunks": total_chunks,
        "api_services": len(by_service),
        "business_rules": len(pack.sources.business_rules),
        "suites_synced": suites_synced,
        "relations_created": relations_created,
    }


def sync_learned_facts_to_kb(
    db: Session,
    project_id: int,
    *,
    pack_slug: str,
    instruction: str,
    facts: list[str],
) -> int:
    """Dual-write verified ReAct learned facts into the unified platform KB for RAG retrieval."""
    clean = [str(f).strip() for f in (facts or []) if str(f).strip() and len(str(f).strip()) >= 6][:10]
    if not clean:
        return 0
    body = sanitize(
        f"# 实测沉淀业务事实（{pack_slug}）\n"
        f"来源任务：{instruction[:120]}\n\n"
        + "\n".join(f"- {item}" for item in clean)
    )
    src = _record_business_source(
        db,
        project_id=project_id,
        source_type="learned_fact",
        title=f"实测沉淀：{instruction[:56]}",
        source_ref=f"learned://{pack_slug}/{datetime.now().strftime('%Y%m%d%H%M%S')}",
        raw_content=body[:20000],
        para_category="area",
        metadata={"pack_slug": pack_slug, "fact_count": len(clean)},
        module_name="learned_memory",
    )
    if src is None:
        return 0
    chunks = [
        {"chunk_type": "learned_fact", "title": f"实测沉淀 #{i + 1}", "content": p, "tags": [pack_slug, "learned_fact"]}
        for i, p in enumerate(chunk_service.slice_text(body))
    ]
    chunk_service.make_chunks(db, src, chunks)
    db.flush()
    return len(clean)


def discover_page_to_knowledge(
    db: Session,
    project_id: int,
    *,
    url: str,
    client_target: str = "desktop_chromium",
    module_name: str = "",
    title: str = "",
    visitor: Any = None,
) -> dict[str, Any]:
    """Visit a live page on desktop or real mobile device and distill its DOM/layout into a page_spec card."""
    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        raise ValueError("url 必须以 http:// 或 https:// 开头")

    if visitor is not None:
        obs = visitor(clean_url)
    else:
        from app.qa_agent.mobile_devices import visit_browser_on_client

        obs = visit_browser_on_client(
            clean_url,
            client_target=client_target or "desktop_chromium",
            owner=f"kb-discover:{project_id}",
            timeout_seconds=30,
        )

    page_title = str(title or obs.get("title") or clean_url).strip()
    ce = obs.get("client_evidence") or {}
    mc = obs.get("mobile_checks") or {}
    dom_items = list(obs.get("interactive_dom_snapshot") or [])[:25]
    dom_lines = [
        f"- `{d.get('css_hint', d.get('tag', ''))}` ({d.get('tag', '')}): {d.get('text') or d.get('aria_label') or d.get('placeholder') or '-'}"
        for d in dom_items
        if isinstance(d, dict)
    ]
    xhr_items = list(obs.get("xhr_requests") or [])[:30]
    xhr_lines = [
        f"- `{x.get('method', 'GET')}` {x.get('url', '')} (HTTP {x.get('status', 0)})"
        for x in xhr_items
        if isinstance(x, dict) and x.get("url")
    ]
    md = "\n".join(
        [
            f"# 页面规范自动探测：{page_title}",
            f"- **目标地址**：{obs.get('final_url') or clean_url}",
            f"- **HTTP 状态**：{obs.get('http_status', 0)}",
            f"- **页面方向 (`dir`)**：{obs.get('dir') or 'ltr'}",
            f"- **采集客户端**：{ce.get('client_kind', client_target)} ({ce.get('device_model', '')} {ce.get('browser_name', '')} {ce.get('browser_version', '')})".strip(),
            f"- **移动端视口校验**：viewport={mc.get('viewport_width', '-')}x{mc.get('viewport_height', '-')}, scrollWidth={mc.get('scroll_width', '-')}, horizontal_overflow={mc.get('horizontal_overflow', False)}",
            f"- **控制台报错数**：{len(obs.get('console_errors') or [])}，**失败请求数**：{len(obs.get('failed_requests') or [])}",
            "",
            "## 依赖 XHR/Fetch 接口",
            *(xhr_lines or ["- （本次加载未捕获到 XHR/Fetch 接口）"]),
            "",
            "## 关键可交互元素锚点",
            *(dom_lines or ["- （未提取到显式交互元素）"]),
            "",
            "## 首屏文本摘录",
            str(obs.get("text") or "")[:1500],
        ]
    )
    saved = upsert_business_card(
        db,
        project_id,
        card_type="page_spec",
        title=f"页面规范：{page_title[:90]}",
        content=md,
        module_name=module_name or "page_discovery",
        tags=["page_spec", str(ce.get("client_kind") or client_target)],
        metadata={
            "url": obs.get("final_url") or clean_url,
            "client_evidence": ce,
            "mobile_checks": mc,
            "interactive_count": len(dom_lines),
            "xhr_count": len(xhr_lines),
            "xhr_requests": xhr_items[:20],
        },
    )
    # Link discovered page entity -> called XHR API entities via KnowledgeRelation
    page_relations = 0
    if saved.get("source_id") and xhr_items:
        from urllib.parse import urlsplit

        page_ent = _ensure_entity(
            db,
            project_id,
            entity_type="page_spec",
            entity_key=f"page_spec:{f'页面规范：{page_title[:90]}'.lower()[:80]}",
            name=f"页面规范：{page_title[:90]}",
            source_id=saved["source_id"],
        )
        seen_paths: set[str] = set()
        for x in xhr_items[:20]:
            raw_xurl = str(x.get("url") or "")
            path = urlsplit(raw_xurl).path
            if not path or path in seen_paths:
                continue
            seen_paths.add(path)
            api_ent = _ensure_entity(
                db,
                project_id,
                entity_type="api",
                entity_key=f"api:{str(x.get('method', 'GET')).upper()}:{path}",
                name=f"{str(x.get('method', 'GET')).upper()} {path}",
                description=raw_xurl[:240],
            )
            if _ensure_relation(
                db,
                project_id,
                from_entity_id=page_ent.id,
                relation_type="calls_api",
                to_entity_id=api_ent.id,
            ):
                page_relations += 1
        db.flush()
    return {
        **saved,
        "final_url": obs.get("final_url") or clean_url,
        "http_status": obs.get("http_status", 0),
        "interactive_count": len(dom_lines),
        "xhr_count": len(xhr_lines),
        "relations_created": page_relations,
        "client_evidence": ce,
        "mobile_checks": mc,
    }


def sync_lanhu_pages_to_kb(
    db: Session,
    project_id: int,
    *,
    job_id: int | None = None,
    limit: int = 40,
) -> dict[str, Any]:
    """Sync captured Lanhu evidence pages (DOM + OCR merged_text) into unified page_spec KB."""
    from app.models.lanhu_evidence import LanhuEvidencePage

    stmt = (
        select(LanhuEvidencePage)
        .where(LanhuEvidencePage.project_id == project_id)
        .order_by(LanhuEvidencePage.id.desc())
        .limit(max(1, min(limit, 100)))
    )
    if job_id is not None:
        stmt = stmt.where(LanhuEvidencePage.job_id == int(job_id))
    pages = list(db.scalars(stmt).all())

    synced = 0
    total_chunks = 0
    for p in pages:
        body_text = (p.merged_text or p.dom_text or p.ocr_text or "").strip()
        if len(body_text) < 10:
            continue
        title = p.page_name or p.page_path or f"蓝湖页面 #{p.id}"
        raw = sanitize(
            f"# 蓝湖原型页面规格：{title}\n"
            f"- 目录：{p.folder or '-'}\n"
            f"- 路径：{p.page_path or '-'}\n"
            f"- 链接：{p.page_url or '-'}\n\n"
            f"{body_text[:16000]}"
        )
        src = _record_business_source(
            db,
            project_id=project_id,
            source_type="page_spec",
            title=f"蓝湖页面：{title[:100]}",
            source_ref=p.page_url or f"lanhu://job/{p.job_id}/page/{p.page_id or p.id}",
            raw_content=raw,
            para_category="area",
            metadata={"lanhu_job_id": p.job_id, "lanhu_page_id": p.page_id, "folder": p.folder},
            module_name=p.folder or "lanhu",
        )
        if src is not None:
            chunks = [
                {"chunk_type": "page_spec", "title": f"蓝湖-{title[:60]} #{i + 1}", "content": part, "tags": ["lanhu", "page_spec"]}
                for i, part in enumerate(chunk_service.slice_text(raw))
            ]
            chunk_service.make_chunks(db, src, chunks)
            synced += 1
            total_chunks += len(chunks)

    if synced > 0:
        db.flush()

    return {"scanned_pages": len(pages), "synced_sources": synced, "total_chunks": total_chunks}
