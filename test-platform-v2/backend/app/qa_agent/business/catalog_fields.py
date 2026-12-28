"""Contract field selection and verified paths through single-object responses."""

from __future__ import annotations

import re

from app.qa_agent.business.contracts import PRIVATE


def _key(name: str) -> str:
    value = re.sub(r"[_\s.-]", "", name).lower()
    return re.sub(r"^(?:source|origin(?:al)?|related|parent)", "", value)


def _key_field(name: str) -> bool:
    return bool(
        re.search(r"(?:_id|_no|_key|_code|_number|_ref|Id|No|Code|Key|Number|Ref)$", name)
        or name.lower() in ("id", "code", "number", "ref", "sku", "key")
    )


def _single(values):
    return values[0] if len(values) == 1 else None


def _match(name: str, fields: dict[str, dict]) -> str | None:
    if name in fields:
        return name
    exact = _single([k for k in fields if _key(k) == _key(name)])
    if exact:
        return exact
    stem = re.sub(r"(?:id|no|number|key|code|ref)$", "", _key(name))
    return _single(
        [k for k in fields if stem and _key_field(k) and re.sub(r"(?:id|no|number|key|code|ref)$", "", _key(k)) == stem]
    )


def _scalar_fields(op: dict, prefix: str = "") -> dict:
    """Return scalar paths at one level, never flatten a nested collection."""
    return {
        f["path"].removeprefix(prefix): f
        for f in op.get("fields") or []
        if f["path"].startswith(prefix)
        and f.get("type") not in ("array", "object")
        and "[]" not in f["path"].removeprefix(prefix)
    }


def _fields(op: dict) -> tuple[str | None, dict, bool]:
    arrays = {f["path"].split("[]")[0] for f in op.get("fields") or [] if "[]" in f["path"]}
    rows = _single(sorted(arrays))
    return rows or None, _scalar_fields(op, f"{rows}[]." if rows is not None else ""), rows is not None


def _subject_fields(op: dict) -> tuple[str | None, dict, bool]:
    rows, fields, many = _fields(op)
    params = _parameter_names(op)
    if rows and len(params) == 1:
        outer = _scalar_fields(op)
        if _match(params[0], outer):
            # A detail response can own an array without being a paged result.
            return None, outer, False
    return rows, fields, many


def _join_ref(key: str, subject: dict, detail: dict, hint: str | None) -> str | None:
    """A child record cannot supply its parent's identity or vice versa."""
    matches = [
        f"{owner}.{found}" for owner, schema in (("main", subject), ("line", detail)) if (found := _match(key, schema))
    ]
    if matches:
        return _single(matches)
    return f"main.{hint}" if hint and hint in subject else None


def _parameter_names(ep: dict) -> list[str]:
    return [p["name"] for p in ep.get("params") or [] if p.get("in") == "path" or p.get("required")]


def _id_type(meta: dict) -> str:
    kind = meta.get("type")
    return kind if kind in ("integer", "string") else ""


def upstream_index(apis: dict, root: str, subject: dict, identity: str) -> dict:
    """Index possible lookup keys once, irrespective of document ordering.

    A lookup must be queried by the identity and confirm that identity plus a
    second, typed owner key. Matching numeric amounts or labels is insufficient.
    """
    candidates: dict[tuple[str, str], list[dict]] = {}
    if not identity or not _id_type(subject.get(identity, {})):
        return candidates
    for path, op in apis.items():
        required = set(_parameter_names(op))
        if path == root or identity not in required or not required <= subject.keys():
            continue
        if any(f.get("type") == "array" or "[]" in f["path"] for f in op.get("fields") or []):
            continue
        fields = _scalar_fields(op)
        shared = {
            k
            for k in subject.keys() & fields.keys()
            if (_key_field(k) or k == identity) and _id_type(subject[k]) and not PRIVATE.search(k)
        }
        if identity not in shared or len(shared) < 2 or not required <= shared:
            continue
        if any(_id_type(fields[k]) != _id_type(subject[k]) for k in shared):
            continue
        if any(_id_type(p) != _id_type(subject[p["name"]]) for p in op.get("params") or [] if p["name"] in required):
            continue
        lookup = {
            "path": path,
            "bindings": {k: "main." + k for k in sorted(required)},
            "joins": {k: "main." + k for k in sorted(shared)},
        }
        if op.get("auth_required"):
            lookup["auth_profile"] = "readonly_api"
        for key in fields.keys() - subject.keys():
            if not _key_field(key) or _key(key) in {"id", "key", "code", "ref", "number", "eventid", "entryid", "sku"}:
                continue
            kind = _id_type(fields[key])
            if kind and not PRIVATE.search(key) and not _match(key, subject):
                candidates.setdefault((key, kind), []).append(lookup)
    return candidates


def upstream_path(index: dict, identity: str, subject: dict, op: dict, fields: dict, key: str) -> dict | None:
    """The target must take and echo the new identifier and share an ownership key."""
    kind = _id_type(fields.get(key, {}))
    param = _single([p for p in op.get("params") or [] if p["name"] == key])
    if not kind or not param or _id_type(param) != kind:
        return None
    # Other required arguments must also be echoed with their original type.
    # A matching bridge ID alone cannot justify querying a different owner.
    required = set(_parameter_names(op)) - {key}
    if not required <= subject.keys() & fields.keys():
        return None
    if any(_id_type(p) != _id_type(subject[p["name"]]) for p in op.get("params") or [] if p["name"] in required):
        return None
    options = []
    for candidate in index.get((key, kind), []):
        shared = fields.keys() & candidate["joins"].keys()
        if not required <= shared or not shared - {identity}:
            continue
        if any(_id_type(fields[k]) != _id_type(subject[k]) for k in shared):
            continue
        options.append(candidate)
        if len(options) > 1:
            return None
    return _single(options)
