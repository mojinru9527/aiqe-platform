"""Extract field meanings and directional candidate links. No values or examples are indexed."""

from __future__ import annotations

from collections import defaultdict
import re


def identifier(name: str) -> str:
    # "valid" and other words ending in "id" are not identifiers.
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*(?:Id|ID|_id|-id)", name):
        return ""
    return re.sub(r"[_-]", "", name).casefold()


def enrich(services: list[dict]) -> None:
    sources: dict[tuple[str, str], set[tuple[str, str, str]]] = defaultdict(set)
    labels: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for service in services:
        for op in service["operations"]:
            for field in op["fields"] + op["params"] + op["request_fields"]:
                name = field.get("name", field.get("path", "")).split(".")[-1]
                token = identifier(name)
                if not token or field["type"] not in ("string", "integer"):
                    continue
                label = field.get("description", "").strip()
                if re.fullmatch(r"[\w -]{2,40}", label):
                    labels[(service["name"], token, field["type"])].add(label.casefold())
            if op["method"] == "GET" and not op["redline"]:
                for field in op["fields"]:
                    token = identifier(field["path"].split(".")[-1])
                    if token:
                        sources[(token, field["type"])].add((service["name"], op["path"], field["path"]))
    for service in services:
        for op in service["operations"]:
            refs = []
            for field in op["params"] + op["request_fields"]:
                name = field.get("name", field.get("path", ""))
                token = identifier(name.split(".")[-1])
                if not token or field["type"] not in ("string", "integer"):
                    continue
                known = labels.get((service["name"], token, field["type"]), set())
                # Multiple descriptions stay ambiguous even if there is just one producer.
                hint = next(iter(known)) if len(known) == 1 else ""
                matches = sources.get((token, field["type"]), set())
                options = sorted(
                    (s, p, k) for s, p, k in matches if (s, p) != (service["name"], op["path"]) or op["method"] != "GET"
                )
                if not options:
                    continue
                options.sort(key=lambda item: item[0] != service["name"])
                refs.append(
                    {
                        "parameter": name,
                        "meaning": hint,
                        "ambiguous": len(known) > 1,
                        "count": len(options),
                        "examples": [{"service": s, "path": p, "field": k} for s, p, k in options[:3]],
                    }
                )
            op["candidate_inputs"] = refs
