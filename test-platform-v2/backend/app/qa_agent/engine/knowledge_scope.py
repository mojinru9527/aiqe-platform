"""One selection policy for planning, runtime, review queries and business execution."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.knowledge import KnowledgeEntity, KnowledgeRelation, KnowledgeSource
from app.models.qa_governance import QaReleaseVersion


def metadata(value: str | dict | None) -> dict:
    if isinstance(value, dict):
        return value
    try:
        result = json.loads(value or "{}")
    except (ValueError, TypeError):
        return {"review_status": "invalid"}
    return result if isinstance(result, dict) else {"review_status": "invalid"}


def assert_version(db: Session, project_id: int, pack_slug: str, version_id: str | None) -> None:
    if version_id and not db.scalar(
        select(QaReleaseVersion.id).filter_by(project_id=project_id, pack_slug=pack_slug, id=version_id)
    ):
        raise APIException(code=409, msg="VERSION_SCOPE_MISMATCH: 版本与当前项目或配置包不匹配", http_status=409)


@dataclass(frozen=True)
class KnowledgeScope:
    project_id: int
    pack_slug: str
    version_id: str | None = None
    environment: str = "test"

    def allows(self, meta: dict, *, bound: bool = False) -> bool:
        if meta.get("review_status", "approved") != "approved" or meta.get("revoked") or meta.get("superseded_by"):
            return False
        owner = meta.get("pack_slug")
        if owner and owner != self.pack_slug:
            return False
        if not owner and not bound and meta.get("scope") != "project":
            return False
        if meta.get("revision") and meta.get("version_id") != self.version_id:
            return False
        if meta.get("version_id") and meta["version_id"] != self.version_id:
            return False
        if meta.get("environment") and meta["environment"] != self.environment:
            return False
        for key in ("effective_from", "expires_at"):
            if meta.get(key):
                try:
                    mark = datetime.fromisoformat(str(meta[key]))
                except ValueError:
                    return False
                if mark.tzinfo is None:
                    mark = mark.replace(tzinfo=UTC)
                if (mark <= datetime.now(UTC)) == (key == "expires_at"):
                    return False
        return True

    def indexed(self, db: Session) -> tuple[set[int], dict[int, str]]:
        """Return candidates only. A business source still needs an intact published graph."""
        rows = db.execute(
            select(
                KnowledgeSource.id,
                KnowledgeSource.module_name,
                KnowledgeSource.metadata_json,
                KnowledgeSource.source_type,
            ).where(
                KnowledgeSource.project_id == self.project_id,
                KnowledgeSource.status == "indexed",
                KnowledgeSource.source_type != "learned_fact",
                KnowledgeSource.is_deleted.is_(False),
                KnowledgeSource.para_category != "archive",
                KnowledgeSource.knowledge_domain == "project",
            )
        )
        ids, business = set(), {}
        for source_id, module, raw, kind in rows:
            meta = metadata(raw)
            if module and not meta.get("pack_slug"):
                meta = {**meta, "pack_slug": module}
            if self.allows(meta):
                ids.add(source_id)
                if kind == "reviewed_business" or meta.get("revision"):
                    business[source_id] = str(meta.get("revision") or "")
        return ids, business

    def sources(self, db: Session) -> set[int]:
        """A partial graph must not leak a stale rule through chunk or relation search."""
        ids, candidates = self.indexed(db)
        if not candidates:
            return ids
        from app.qa_agent.business.registry import build_plan, resolve, scoped

        safe = ids.difference(candidates)
        try:
            pack = resolve(db, self)
        except APIException:
            return safe
        edges = self.graph(db, ids)
        for row in db.scalars(scoped(self).filter_by(status="approved")):
            source = row.graph.get("source_id")
            if candidates.get(source) != row.id:
                continue
            try:
                build_plan(db, self, pack, row, "preview", indexed=ids, edges=edges)
            except (APIException, ValueError, KeyError, TypeError):
                continue
            safe.add(source)
        return safe

    def graph(self, db: Session, source_ids: set[int]) -> list[dict[str, Any]]:
        """Both approved nodes and the edge must be independently in scope."""
        nodes = {}
        for node in db.scalars(select(KnowledgeEntity).filter_by(project_id=self.project_id, review_status="approved")):
            if node.source_id is not None and node.source_id not in source_ids:
                continue
            if self.allows(metadata(node.metadata_json), bound=node.source_id in source_ids):
                nodes[node.id] = node
        if not nodes:
            return []
        edges = db.scalars(
            select(KnowledgeRelation)
            .filter_by(project_id=self.project_id, review_status="approved")
            .order_by(KnowledgeRelation.id)
        )
        result = []
        for edge in edges:
            left, right = nodes.get(edge.from_entity_id), nodes.get(edge.to_entity_id)
            meta = metadata(edge.metadata_json)
            if not left or not right or not self.allows(meta, bound=True):
                continue
            result.append(
                {
                    "id": edge.id,
                    "from_id": left.id,
                    "to_id": right.id,
                    "from": left.name,
                    "to": right.name,
                    "relation": edge.relation_type,
                    "from_type": left.entity_type,
                    "to_type": right.entity_type,
                    "from_key": left.entity_key,
                    "to_key": right.entity_key,
                    "source_id": left.source_id,
                    "revision": meta.get("revision"),
                    "binding": meta.get("binding", {}),
                    "description": left.description[:240],
                }
            )
        return result


def project_evidence(db: Session, scope: KnowledgeScope, terms: list[str], lanhu_project: str) -> list[dict]:
    """Legacy project documents are context only. No unbound data in a multi-pack project."""
    from app.models.lanhu_evidence import LanhuEvidenceJob, LanhuEvidencePage
    from app.models.qa_agent import QaAgentPack
    from app.models.requirement import RequirementDocument
    from app.qa_agent.verification.retrieval import relevant_excerpt

    unrelated = db.scalar(
        select(QaAgentPack.id)
        .where(QaAgentPack.project_id == scope.project_id, QaAgentPack.slug != scope.pack_slug)
        .limit(1)
    )
    hits = []
    for row in db.scalars(
        select(RequirementDocument).where(
            RequirementDocument.project_id == scope.project_id,
            RequirementDocument.status.in_(("uploaded", "parsed", "generated", "imported")),
        )
    ):
        if not scope.allows(metadata(row.extraction_meta), bound=not unrelated):
            continue
        match = relevant_excerpt(row.content, terms, 360)
        if match or relevant_excerpt(row.title, terms, 120):
            hits.append(
                {
                    "id": f"req:{row.id}",
                    "title": row.title,
                    "source": "requirement",
                    "snippet": match or row.content[:360],
                    "ref": str(row.id),
                }
            )
    if lanhu_project:
        stmt = (
            select(LanhuEvidencePage)
            .join(LanhuEvidenceJob, LanhuEvidenceJob.id == LanhuEvidencePage.job_id)
            .where(
                LanhuEvidencePage.project_id == scope.project_id,
                LanhuEvidenceJob.project_id == scope.project_id,
                LanhuEvidenceJob.doc_id == lanhu_project,
            )
        )
        for page in db.scalars(stmt):
            body = page.merged_text or page.dom_text or page.ocr_text or ""
            match = relevant_excerpt(body, terms, 360)
            if match or relevant_excerpt(page.page_name, terms, 120):
                hits.append(
                    {
                        "id": f"lanhu:{page.id}",
                        "title": page.page_name,
                        "source": "lanhu",
                        "snippet": match or body[:360],
                        "ref": str(page.job_id),
                    }
                )
    return hits
