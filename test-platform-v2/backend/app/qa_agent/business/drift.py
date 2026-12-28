"""Compare imported operations against the bindings a reviewed rule actually uses."""

from __future__ import annotations

from copy import deepcopy

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Definition
from app.qa_agent.business.drafting import _fields
from app.qa_agent.business.learning import _record
from app.qa_agent.business.registry import catalog, dependency_digest, propose, resolve, scoped
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest


def _renames(before: dict, after: dict, rows: str | None) -> dict[str, str]:
    old_rows, old, _ = _fields(before)
    new_rows, new, _ = _fields(after)
    if old_rows != new_rows or old_rows != rows:
        return {}

    def signature(f):
        return (f.get("description"), f.get("type"), f.get("format"))

    changes = {}
    for name, field in old.items():
        if name in new or not field.get("description") or not field.get("type"):
            continue
        if sum(signature(f) == signature(field) for f in old.values()) != 1:
            continue
        matches = [key for key, other in new.items() if signature(other) == signature(field)]
        if len(matches) == 1 and matches[0] not in old:
            changes[name] = matches[0]
    return changes


def _rewrite(data: dict, name: str, changes: dict) -> None:
    def rewrite_ref(ref):
        if ref and ref.startswith(name + ".") and ref[len(name) + 1 :] in changes:
            return name + "." + changes[ref[len(name) + 1 :]]
        return ref

    def keys(mapping):
        result = {changes.get(k, k): v for k, v in mapping.items()}
        if len(result) != len(mapping):
            raise ValueError("rename collision")
        return result

    if data["sources"][0]["name"] == name:
        data["identity"] = changes.get(data["identity"], data["identity"])
        data["applies"] = keys(data["applies"])
    for src in data["sources"]:
        if src["name"] == name:
            src["joins"] = keys(src["joins"])
            src["filters"] = keys(src["filters"])
            src["event_id"] = changes.get(src["event_id"], src["event_id"])
        for key in ("bindings", "joins"):
            src[key] = {k: rewrite_ref(v) for k, v in src[key].items()}
    for check in data["checks"]:
        if check["source"] == name:
            check["field"] = changes.get(check["field"], check["field"])
        check["reference"] = rewrite_ref(check["reference"])


def learn_contract(db: Session, scope: KnowledgeScope, previous, *, actor: str) -> list[dict]:
    rows = list(db.scalars(scoped(scope).filter_by(status="approved")))
    if not rows:
        return []
    active = resolve(db, scope)
    before, after = catalog(previous), catalog(active)
    events = []
    for row in rows:
        data = deepcopy(row.definition)
        changed = []
        mapping = {}
        try:
            if (
                dependency_digest(db, scope, active, Definition.model_validate(data))
                == row.provenance["binding_digest"]
            ):
                continue
            for src in data["sources"]:
                path = src["path"]
                if src["channel"] != "api" or before.get(path) == after.get(path):
                    continue
                changed.append(path)
                alterations = _renames(before.get(path) or {}, after.get(path) or {}, src["rows"])
                if alterations:
                    _rewrite(data, src["name"], alterations)
                    mapping[src["name"]] = alterations
            if changed:
                candidate = propose(
                    db,
                    scope,
                    Definition.model_validate(data),
                    parent_id=row.id,
                    actor=actor,
                    origin="contract",
                    context={"paths": changed, "renames": mapping},
                )
                events.append({"id": candidate.id, "status": candidate.status, "title": candidate.title})
        except (ValueError, APIException):
            events.append(
                _record(
                    db,
                    scope,
                    "import:" + stable_digest([row.id, changed]),
                    "contract",
                    "契约或依赖已变动，请重新绑定 · " + row.title,
                    row=row,
                )
            )
    return events
