"""Normalize structured, sanitized search exports, without retaining business IDs."""

import re
from collections import defaultdict

from app.qa_agent.business.process_graph import Event
from app.qa_agent.pack_loader import stable_digest


def snapshots(rows, environment):
    """Require a complete ordered object stream, including an initial snapshot and end marker."""
    groups = defaultdict(list)
    for row in rows:
        source = row.get("_source", row)
        if not environment or source["fields"]["log_env"] != environment:
            raise ValueError("Mixed or unbound log environments")
        obj = source["business"]
        keys = [k for k in obj if re.fullmatch(r"(?:id|[A-Za-z]\w{0,38}(?:Id|_id))", k)]
        if len(keys) != 1 or type(obj[keys[0]]) not in (str, int) or not str(obj[keys[0]]).strip():
            raise ValueError("Need a unique object key")
        key = keys[0]
        if type(source["event"]["sequence"]) is not int:
            raise ValueError("Non-integer event sequence")
        groups[key, stable_digest([environment, key, obj[key]])].append(source)
    result = []
    for (key, case), stream in groups.items():
        stream.sort(key=lambda row: row["event"]["sequence"])
        items = [s["business"] for s in stream]
        if len(stream) < 2 or stream[0]["event"]["sequence"] != 0 or stream[0]["event"]["outcome"] != "success":
            raise ValueError("Initial state missing")
        candidates = []
        if any(obj.keys() != items[0].keys() for obj in items):
            raise ValueError("Inconsistent object shape")
        for field in items[0].keys() - {key, "amount_minor", "currency"}:
            values = [obj[field] for obj in items]
            if not re.fullmatch(r"[A-Za-z]\w{0,39}", field) or not all(
                type(v) is type(values[0]) and type(v) in (str, int, bool) for v in values
            ):
                raise ValueError("Unsupported state type")
            if len(set(values)) > 1:
                candidates.append(field)
        if len(candidates) != 1:
            raise ValueError("No unique changing state field")
        state = candidates[0]
        machine = (key.removesuffix("Id").removesuffix("_id") or "object") + "." + state
        for i, row in enumerate(stream[1:], 1):
            obj = items[i]
            meta = row["event"]
            if meta["outcome"] not in ("success", "failure") or any(
                items[0].get(k) != obj.get(k) for k in ("amount_minor", "currency")
            ):
                raise ValueError("Unknown outcome or inconsistent amounts")
            result.append(
                Event(
                    case=case,
                    step=meta["sequence"],
                    machine=machine,
                    before=str(items[i - 1][state]),
                    after=str(obj[state]),
                    final="end" in meta["type"] if isinstance(meta["type"], list) else False,
                    service=row["service"]["name"],
                    method=row["http"]["request"]["method"],
                    path=row["url"]["path"],
                    code=200 if meta["outcome"] == "success" else 400,
                    error=row.get("error", {}).get("type", ""),
                    amount_minor=obj.get("amount_minor"),
                    currency=obj.get("currency"),
                )
            )
    return result
