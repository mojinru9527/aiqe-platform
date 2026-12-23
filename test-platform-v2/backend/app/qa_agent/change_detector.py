"""Swagger/OpenAPI diff & Lanhu/requirement change ingestion for AI Case Compilation."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.api_asset import ApiEndpoint
from app.models.lanhu_evidence import LanhuEvidencePage, LanhuOcrBlock
from app.models.requirement import RequirementDocument

_SIDE_EFFECT_HINT_RE = re.compile(
    r"\b(save|create|add|update|edit|delete|remove|pay|charge|withdraw|refund|audit|publish|submit|bind|unbind|logout|login|sync|refresh)\b",
    re.IGNORECASE,
)


def parse_openapi_text(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = yaml.safe_load(text)
    if not isinstance(parsed, dict):
        raise ValueError("OpenAPI document must be a JSON or YAML object")
    return parsed


def extract_operations(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Flatten OpenAPI 3 / Swagger 2 paths into `METHOD /path` operation maps."""
    ops: dict[str, dict[str, Any]] = {}
    paths = spec.get("paths")
    if not isinstance(paths, dict):
        return ops
    for path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, meta in methods.items():
            m = method.upper()
            if m not in {"GET", "POST", "PUT", "PATCH", "DELETE"} or not isinstance(meta, dict):
                continue
            key = f"{m} {path}"
            params = []
            for p in meta.get("parameters") or []:
                if isinstance(p, dict) and p.get("name"):
                    params.append(
                        {
                            "name": p["name"],
                            "in": p.get("in", "query"),
                            "required": bool(p.get("required", False)),
                        }
                    )
            is_write = m != "GET" or bool(_SIDE_EFFECT_HINT_RE.search(path))
            ops[key] = {
                "method": m,
                "path": path,
                "summary": str(meta.get("summary") or meta.get("description") or "")[:200],
                "tags": list(meta.get("tags") or []),
                "parameters": params,
                "has_request_body": bool(meta.get("requestBody")),
                "side_effect": "WRITE_OR_STATEFUL" if is_write else "READ_ONLY",
                "suggested_risk": "L1" if m != "GET" else "L0",
            }
    return ops


def diff_openapi_specs(baseline_spec: dict[str, Any], candidate_spec: dict[str, Any]) -> dict[str, Any]:
    """Compute actionable endpoint-level diff between two OpenAPI specs."""
    base_ops = extract_operations(baseline_spec)
    cand_ops = extract_operations(candidate_spec)

    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []

    for key, op in sorted(cand_ops.items()):
        if key not in base_ops:
            added.append(op)
        else:
            prev = base_ops[key]
            changes: list[str] = []
            if prev["parameters"] != op["parameters"]:
                changes.append("parameters_changed")
            if prev["has_request_body"] != op["has_request_body"]:
                changes.append("request_body_changed")
            if prev["summary"] != op["summary"]:
                changes.append("summary_changed")
            if changes:
                modified.append({**op, "changes": changes})

    for key, op in sorted(base_ops.items()):
        if key not in cand_ops:
            removed.append(op)

    return {
        "baseline_total": len(base_ops),
        "candidate_total": len(cand_ops),
        "added_count": len(added),
        "modified_count": len(modified),
        "removed_count": len(removed),
        "added": added[:80],
        "modified": modified[:80],
        "removed": removed[:80],
    }


def load_project_endpoints_context(
    db: Session,
    project_id: int,
    *,
    endpoint_ids: list[int] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Read real imported ApiEndpoint contracts for the target project (fixes main tool_impls gap)."""
    stmt = select(ApiEndpoint).where(ApiEndpoint.project_id == int(project_id))
    if endpoint_ids:
        stmt = stmt.where(ApiEndpoint.id.in_(endpoint_ids))
    stmt = stmt.order_by(ApiEndpoint.id.asc()).limit(max(1, min(limit, 50)))
    rows = list(db.scalars(stmt))
    out: list[dict[str, Any]] = []
    for row in rows:
        method = str(getattr(row, "method", "GET") or "GET").upper()
        path = str(getattr(row, "path", "") or "")
        out.append(
            {
                "id": row.id,
                "method": method,
                "path": path,
                "summary": str(getattr(row, "summary", "") or getattr(row, "name", "") or "")[:200],
                "tags": getattr(row, "tags", None) or [],
                "side_effect": "WRITE_OR_STATEFUL" if method != "GET" else "READ_ONLY",
                "source_ref": f"api_endpoint:{row.id}:{method}:{path}",
            }
        )
    return out


def load_lanhu_and_requirement_context(
    db: Session,
    project_id: int,
    *,
    requirement_id: int | None = None,
    lanhu_job_id: int | None = None,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Gather project RequirementDocument & LanhuEvidencePage OCR excerpts for AI test compilation."""
    snippets: list[dict[str, Any]] = []
    total_chars = 0

    req_stmt = select(RequirementDocument).where(RequirementDocument.project_id == int(project_id))
    if requirement_id:
        req_stmt = req_stmt.where(RequirementDocument.id == int(requirement_id))
    req_stmt = req_stmt.order_by(RequirementDocument.id.desc()).limit(5)
    for doc in db.scalars(req_stmt):
        text = str(getattr(doc, "content", "") or getattr(doc, "parsed_content", "") or "")[:3000]
        if text and total_chars < max_chars:
            snippets.append(
                {
                    "source_ref": f"requirement:{doc.id}",
                    "title": str(getattr(doc, "title", "") or getattr(doc, "filename", "") or f"Requirement #{doc.id}"),
                    "excerpt": text,
                }
            )
            total_chars += len(text)

    if lanhu_job_id:
        pages = list(
            db.scalars(
                select(LanhuEvidencePage)
                .where(LanhuEvidencePage.job_id == int(lanhu_job_id))
                .order_by(LanhuEvidencePage.id.asc())
                .limit(10)
            )
        )
        for page in pages:
            blocks = list(
                db.scalars(
                    select(LanhuOcrBlock)
                    .where(LanhuOcrBlock.page_id == page.id)
                    .order_by(LanhuOcrBlock.id.asc())
                    .limit(40)
                )
            )
            joined = "\n".join(str(getattr(b, "text", "") or "") for b in blocks if getattr(b, "text", ""))[:2000]
            if joined and total_chars < max_chars:
                snippets.append(
                    {
                        "source_ref": f"lanhu_page:{page.id}",
                        "title": str(getattr(page, "page_name", "") or f"Lanhu Page #{page.id}"),
                        "excerpt": joined,
                    }
                )
                total_chars += len(joined)

    return {"snippets": snippets, "total_chars": total_chars}


def load_pack_openapi_operations(pack_dir: str, openapi_files: list[str], limit: int = 40) -> list[dict[str, Any]]:
    """Fallback loader reading OpenAPI files declared in `sources.yaml`."""
    ops_list: list[dict[str, Any]] = []
    base = Path(pack_dir) if pack_dir else Path.cwd()
    for rel in openapi_files:
        p = Path(rel) if Path(rel).is_absolute() else (base / rel).resolve()
        if not p.is_file():
            continue
        try:
            spec = parse_openapi_text(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for op in extract_operations(spec).values():
            ops_list.append({**op, "source_ref": f"openapi:{p.name}:{op['method']}:{op['path']}"})
            if len(ops_list) >= limit:
                return ops_list
    return ops_list
