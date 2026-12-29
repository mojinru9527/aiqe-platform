"""Scoped review console. Back-office reads never trigger an observation or network call."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.business_revision import QaBusinessRevision as Revision
from app.models.qa_governance import QaKnowledgeFeedbackLog as Signal, QaReleaseVersion
from app.qa_agent.business.contracts import Definition
from app.qa_agent.business.learning import signals
from app.qa_agent.business.registry import (
    build_plan,
    catalog,
    dependency_digest,
    impacts,
    invalid,
    propose,
    resolve,
    scoped,
    validate_import,
)
from app.qa_agent.engine.flywheel import load_effective_knowledge_rules
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.services.audit_service import write_audit


def diff(old: Any, new: Any, name: str = "") -> list[dict]:
    if isinstance(old, list) and isinstance(new, list) and name in {"sources", "checks"}:
        key = "name" if name == "sources" else "id"
        result = diff({v[key]: v for v in old}, {v[key]: v for v in new}, name)
        if [x[key] for x in old] != [x[key] for x in new]:
            result.append({"field": name + ".order", "before": [x[key] for x in old], "after": [x[key] for x in new]})
        return result
    if isinstance(old, dict) and isinstance(new, dict):
        return [
            item
            for k in sorted(old.keys() | new.keys())
            for item in diff(old.get(k), new.get(k), (name + "." if name else "") + k)
        ]
    if type(old) is type(new) and old == new:
        return []
    return [{"field": name, "before": old, "after": new}]


def summary(row: Revision) -> dict:
    return {
        "id": row.id,
        "title": row.title,
        "rule_key": row.rule_key,
        "status": row.status,
        "parent_id": row.parent_id,
        "author": row.author,
        "reviewer": row.reviewer,
        "review_note": row.review_note,
        "created_at": row.created_at.isoformat(),
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "definition": row.definition,
        "provenance": row.provenance,
        "edge_ids": row.graph.get("edge_ids", []),
    }


def _queue(db: Session, scope: KnowledgeScope) -> list[dict]:
    groups: dict[str, dict] = {}
    for row in db.scalars(signals(scope).order_by(Signal.applied_at.desc(), Signal.id.desc())):
        payload = row.payload_json
        group = groups.setdefault(
            payload["key"],
            {
                **payload,
                "title": row.title,
                "id": row.id,
                "last_seen": row.applied_at.isoformat(),
                "run_ids": [],
                "count": 0,
            },
        )
        group["count"] += 1
        if row.session_id.startswith("run-") and len(group["run_ids"]) < 20:
            group["run_ids"].append(row.session_id)
    return list(groups.values())


def signal(db: Session, scope: KnowledgeScope, signal_id: str) -> Signal:
    row = db.scalar(signals(scope).filter_by(id=signal_id))
    if not row:
        invalid("当前范围内未找到观察", 404)
    return row


def dismiss(db: Session, scope: KnowledgeScope, signal_id: str, actor: str):
    row = signal(db, scope, signal_id)
    if row.payload_json["review_status"] != "pending":
        invalid("只能忽略待处理的观察")
    for item in db.scalars(signals(scope).where(Signal.payload_json["key"].as_string() == row.payload_json["key"])):
        item.payload_json = {**item.payload_json, "review_status": "dismissed", "reviewer": actor}
    write_audit(
        db, project_id=scope.project_id, username=actor, action="qa.business.dismiss", target=row.id, detail=row.title
    )
    db.flush()
    return {"id": row.id, "status": "dismissed"}


def submit(
    db: Session,
    scope: KnowledgeScope,
    definition: Definition,
    *,
    actor: str,
    parent_id: str | None,
    signal_id: str | None,
) -> dict:
    context = {}
    if signal_id:
        item = signal(db, scope, signal_id)
        if item.payload_json.get("revision") and item.payload_json["revision"] != parent_id:
            invalid("请基于该观察对应的当前修订提交")
        context = {
            "signal_id": signal_id,
            "run_id": item.session_id,
            "evidence_digest": item.payload_json["evidence_digest"],
        }
    row = propose(
        db,
        scope,
        definition,
        actor=actor,
        parent_id=parent_id,
        origin="observation" if context else "manual",
        context=context,
    )
    return summary(row)


def workspace(db: Session, scope: KnowledgeScope) -> dict:
    from app.qa_agent.business.library import lookup, overview
    from app.qa_agent.business.discovery import describe_evidence
    from app.qa_agent.business.journeys import describe
    from app.qa_agent.business.journey_graph import suggestions
    imported=lookup(db,scope)
    pack = resolve(db, scope)
    rows = list(db.scalars(scoped(scope).order_by(Revision.created_at.desc(), Revision.id.desc())))
    active = {row.rule_key: row.id for row in rows if row.status == "approved"}
    # A proposal without a parent may predate a publish/revoke cycle.
    # Batch the same lineage check that approval repeats inside its transaction.
    revocations = {
        key: ident
        for key, ident in db.execute(
            scoped(scope)
            .with_only_columns(Revision.rule_key, Revision.id)
            .filter_by(status="revoked")
            .order_by(Revision.reviewed_at, Revision.id)
        )
    }
    by_id = {row.id: row for row in rows}
    items = []
    for row in rows:
        item = summary(row)
        parent = by_id.get(row.parent_id)
        item["changes"] = diff(parent.definition, row.definition) if parent else []
        if parent and parent.provenance["binding_digest"] != row.provenance["binding_digest"]:
            item["changes"].append(
                {
                    "field": "binding_digest",
                    "before": parent.provenance["binding_digest"],
                    "after": row.provenance["binding_digest"],
                }
            )
        issue = ""
        try:
            if row.status == "approved":
                prefix = row.definition.get("subject_prefix") or ""
                build_plan(db, scope, pack, row, prefix + "1")
            elif row.status == "pending":
                validate_import(db, scope, row)
                if row.parent_id != active.get(row.rule_key):
                    issue = "生效规则已变化，请以当前规则为准重新核对"
                elif not row.parent_id and row.provenance.get("after_revocation") != revocations.get(row.rule_key):
                    issue = "提交后该规则已被撤销，请基于当前状态重新提交"
                elif (
                    dependency_digest(db, scope, pack, Definition.model_validate(row.definition))
                    != row.provenance["binding_digest"]
                ):
                    issue = "依赖的资料、环境或契约已更新，请重新确认"
        except APIException as exc:
            issue = exc.msg
        except ValueError:
            issue = "数据格式不兼容，请编辑后重新提交"
        item["issue"] = issue
        items.append(item)
    docs = load_effective_knowledge_rules(
        db,
        project_id=scope.project_id,
        pack_slug=scope.pack_slug,
        pack=pack,
        version_id=scope.version_id,
        environment=scope.environment,
        max_rules=None,
    )
    version = db.get(QaReleaseVersion, scope.version_id) if scope.version_id else None
    endpoints = [
        {k: ep.get(k) for k in ("path", "summary", "fields", "params", "operation_id", "auth_required")}
        for ep in catalog(pack).values()
    ]
    return {
        "pack_slug": scope.pack_slug,
        "environment": scope.environment,
        "version_id": scope.version_id,
        "release_status": version.status if version else None,
        "endpoints": endpoints,
        "library": {**overview(imported), "journeys": describe(db, scope, pack), "discovery": describe_evidence(db,scope,pack), "flow_candidates": suggestions(imported)},
        "roles": [
            k for k, p in pack.auth_profiles.items() if p.kind == "bearer" and scope.environment in p.environments
        ],
        "documents": [r for r in docs if r.get("authority") != "lead"],
        "revisions": items,
        "impacts": dict(impacts(db, scope)),
        "signals": _queue(db, scope),
    }
