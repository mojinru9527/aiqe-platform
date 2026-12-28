"""Compare imported operations against the bindings a reviewed rule actually uses."""

from __future__ import annotations

from copy import deepcopy

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Definition, Source
from app.qa_agent.business.catalog_fields import _fields, _key_field, _parameter_names, _scalar_fields
from app.qa_agent.business.drafting import check_label
from app.qa_agent.business.evaluate import fields_used
from app.qa_agent.business.learning import _record
from app.qa_agent.business.registry import catalog, dependency_digest, operation_binding, propose, resolve, scoped
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest


def _renames(old: dict, new: dict) -> dict[str, str]:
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


def _rewrite(data: dict, name: str, changes: dict, fields: dict) -> None:
    def rewrite_ref(ref):
        if ref and ref.startswith(name + ".") and ref[len(name) + 1 :] in changes:
            return name + "." + changes[ref[len(name) + 1 :]]
        return ref

    def keys(mapping):
        result = {changes.get(k, k): v for k, v in mapping.items()}
        if len(result) != len(mapping):
            raise ValueError("rename collision")
        return result

    if name == "line":
        data["line_key"] = changes.get(data["line_key"], data["line_key"])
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
            key = check["field"]
            if key in changes and check["label"] == f"核对 {key}":
                check["label"] = check_label(changes[key], fields)
            check["field"] = changes.get(key, key)
        check["reference"] = rewrite_ref(check["reference"])


def _update_fields(data: dict, name: str, old: dict, new: dict, mapping: dict[str, dict[str, str]]) -> list[str]:
    used = fields_used(Definition.model_validate(data))[name]
    for key in used & old.keys() & new.keys():
        if any(old[key].get(k) != new[key].get(k) for k in ("type", "format")):
            raise ValueError("field type changed")
    changes = {k: v for k, v in _renames(old, new).items() if k in used}
    if changes:
        _rewrite(data, name, changes, new)
        mapping[name] = changes
    return sorted((old.keys() - new.keys()) & fields_used(Definition.model_validate(data))[name])


def _bridge(src: dict, missing: str, old: dict, new: dict, apis: dict, excluded: set[str]) -> tuple[dict, str] | None:
    """Only propose a single-record intermediate lookup anchored by an old composite join.

    Do not fall back to amounts, labels or a shared account. The extra source must
    echo the missing identity and another independent key, and be queried by
    that identity. Execution will verify them both before using its new key.
    """
    joins = src["joins"]
    if missing not in joins or not _key_field(missing):
        return None
    fresh = {k for k in new.keys() - old.keys() if _key_field(k) and k.lower() not in {"id", "code", "key", "ref"}}
    if not fresh:
        return None
    options = []
    for path, ep in apis.items():
        if path in excluded:
            continue
        params = set(_parameter_names(ep))
        if missing not in params or not params <= joins.keys():
            continue
        _, fields, many = _fields(ep)
        if many or any(f.get("type") == "array" for f in ep.get("fields", [])):
            continue

        def same_type(key: str, expected: dict, available=fields) -> bool:
            t = available.get(key, {}).get("type")
            return t in ("string", "integer") and t == expected.get(key, {}).get("type")

        verified = {k: ref for k, ref in joins.items() if _key_field(k) and same_type(k, old)}
        if missing not in verified or len(set(verified.values())) < 2 or not params <= verified.keys():
            continue
        for key in sorted(fresh):
            if same_type(key, new):
                options.append((path, params, verified, key))
    if len(options) != 1:
        return None
    path, params, verified, key = options[0]
    lookup = Source(
        name="link_" + stable_digest([path, src["name"]])[:8],
        path=path,
        bindings={k: verified[k] for k in sorted(params)},
        joins=verified,
        auth_profile=src["auth_profile"] if apis[path].get("auth_required") else None,
    )
    return lookup.model_dump(mode="json"), key


def _adapt(data: dict, before: dict, after: dict) -> dict:
    """Preserve the obligations. If a used field disappears, do not propose a broken rule."""
    changed: list[str] = []
    mapping: dict[str, dict[str, str]] = {}
    bridges = []
    excluded = {s["path"] for s in data["sources"]}
    for src in list(data["sources"]):
        path, name = src["path"], src["name"]
        if src["channel"] != "api" or operation_binding(before.get(path)) == operation_binding(after.get(path)):
            continue
        changed.append(path)
        prior, active = before.get(path) or {}, after.get(path) or {}
        if not prior or not active:
            raise ValueError("operation removed")
        if src["collection"]:
            old_rows, old, _ = _fields(prior)
            new_rows, new, _ = _fields(active)
            if old_rows != new_rows:
                raise ValueError("collection shape changed")
        else:
            prefix = src["rows"] + "." if src["rows"] else ""
            old, new = _scalar_fields(prior, prefix), _scalar_fields(active, prefix)
            if src is data["sources"][0] and data["lines"]:
                prefix += data["lines"] + "[]."
                previous_lines = _scalar_fields(prior, prefix)
                next_lines = _scalar_fields(active, prefix)
                if _update_fields(data, "line", previous_lines, next_lines, mapping):
                    raise ValueError("no unique replacement for detail fields")
        missing = _update_fields(data, name, old, new, mapping)
        lost = old.keys() - new.keys()
        if not missing:
            continue
        link = _bridge(src, missing[0], old, new, after, excluded) if len(missing) == 1 else None
        if not link:
            raise ValueError("no unique replacement")
        lookup, key = link
        removed = missing[0]
        upstream = src["joins"].pop(removed)
        src["joins"][key] = lookup["name"] + "." + key
        data["sources"].insert(data["sources"].index(src), lookup)
        if lost & fields_used(Definition.model_validate(data))[name]:
            raise ValueError("missing field is still required by another check")
        excluded.add(lookup["path"])
        bridges.append({"target": path, "removed": removed, "upstream": upstream, "path": lookup["path"], "key": key})
    return {"paths": changed, "renames": mapping, "bridges": bridges}


def learn_contract(db: Session, scope: KnowledgeScope, previous, *, actor: str) -> list[dict]:
    rows = list(db.scalars(scoped(scope).filter_by(status="approved")))
    if not rows:
        return []
    active = resolve(db, scope)
    before, after = catalog(previous), catalog(active)
    events = []
    for row in rows:
        data = deepcopy(row.definition)
        changed = [
            src["path"]
            for src in data["sources"]
            if src["channel"] == "api"
            and operation_binding(before.get(src["path"])) != operation_binding(after.get(src["path"]))
        ]
        try:
            if (
                dependency_digest(db, scope, active, Definition.model_validate(data))
                == row.provenance["binding_digest"]
            ):
                continue
            if changed:
                context = _adapt(data, before, after)
                candidate = propose(
                    db,
                    scope,
                    Definition.model_validate(data),
                    parent_id=row.id,
                    actor=actor,
                    origin="contract",
                    context=context,
                )
                events.append({"id": candidate.id, "status": candidate.status, "title": candidate.title})
        except (ValueError, APIException):
            events.append(
                _record(
                    db,
                    scope,
                    "import:" + stable_digest([row.id, changed]),
                    "contract",
                    "契约变化后无法唯一确定原关联，请重新绑定 · " + row.title + " · " + "、".join(changed),
                    row=row,
                )
            )
    return events
