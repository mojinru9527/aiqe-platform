"""Extract bounded Spring call metadata offline. Never load classes or unpack archives."""

import argparse
import json
import re
import zipfile
from pathlib import Path

from app.qa_agent.business.process_graph import Evidence, SourceHint, Event

# Deliberately limited to literal mappings, local calls and unambiguous methods.
_MAPPING = re.compile(
    r'@(Get|Post|Put|Delete|Patch|Request)Mapping\s*\(\s*(?:(?:value|path)\s*=\s*)?"(/[\w/-]*)"([^)]*)\)'
)
_METHOD = re.compile(r"\b(?:public|private|protected)\s+[\w<>,.?\[\] \t]+?\s+(\w+)\s*\(")
_CALL = re.compile(r"(?<![\w.])(?:(\w+)\s*\.\s*)?(\w+)\s*\(")
_BRANCH = re.compile(r"\breturn\s+([A-Z]\w{0,39}\.[A-Za-z]\w{0,39})\s*;")
_MASK = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)


def _methods(text):
    masked = _MASK.sub(lambda m: " " * len(m[0]), text)
    cls = re.search(r"\bclass\s+(\w+)", masked)
    if not cls:
        return
    prefix = [m for m in _MAPPING.finditer(text, 0, cls.start()) if masked[m.start()] == "@"]
    root = prefix[-1][2] if prefix else ""
    previous = cls.end()
    for match in _METHOD.finditer(masked):
        opening = masked.find("{", match.end(), match.end() + 4096)
        if opening < 0 or ";" in masked[match.end() : opening]:
            continue
        depth = 1
        end = opening + 1
        while depth and end < len(masked):
            depth += (masked[end] == "{") - (masked[end] == "}")
            end += 1
        if depth:
            break
        routes = []
        for annotation in _MAPPING.finditer(text, previous, match.start()):
            if masked[annotation.start()] != "@":
                continue
            method = annotation[1].upper()
            if method == "REQUEST":
                verb = re.search(r"RequestMethod\.(GET|POST|PUT|DELETE|PATCH)", annotation[3])
                if not verb:
                    continue
                method = verb[1]
            routes.append((method, root.rstrip("/") + annotation[2]))
        markers = sorted(set(re.findall(r"@([A-Za-z]\w{0,38})\b", masked[previous : match.start()])))
        previous = end
        yield (cls[1], match[1]), masked[opening + 1 : end - 1], routes, markers


def _domain(body, enums):
    # An enum assigned to a local passed directly into the returned wrapper.
    matches = set()
    for kind, var in re.findall(r"\b(\w+)\s+(\w+)\s*=", body):
        if kind in enums and re.search(r"\breturn\s+(?:new\s+)?[\w.<>]+\s*\(\s*" + re.escape(var) + r"\s*\)\s*;", body):
            matches.add(kind)
    return enums[matches.pop()] if len(matches) == 1 else ([], "")


def extract(archive, service):
    methods, routes, enums, markers = {}, {}, {}, {}
    total = 0
    with zipfile.ZipFile(archive) as z:
        if len(z.infolist()) > 20000:
            raise ValueError("Too many source entries")
        for item in z.infolist():
            if not item.filename.endswith(".java") or "/test/" in item.filename:
                continue
            total += item.file_size
            if total > 32_000_000 or item.file_size > 500_000:
                raise ValueError("Source budget exceeded")
            text = z.read(item).decode("utf-8-sig")
            enum = re.search(r"\benum\s+(\w+)\s*\{([^;{}]+)[;}]", _MASK.sub(lambda m: " " * len(m[0]), text))
            if enum:
                fields = re.sub(r"\([^()]*\)", "", enum[2]).strip().rstrip(",").split(",")
                if 1 < len(fields) <= 64 and all(re.fullmatch(r"\s*[A-Za-z]\w{0,48}\s*", s) for s in fields):
                    # Only a short noun from the enum's own documentation is eligible as a synonym.
                    docs = re.findall(r"/\*\*((?:(?!\*/).){1,1000})\*/", text[: enum.start()], re.S)
                    nouns = set(
                        re.findall(
                            r"的([一-鿿]{1,10}(?:状态|关系|类别|类型|级别|阶段))(?=[，。\s：,])",
                            docs[-1] if docs else "",
                        )
                    )
                    meaning = nouns.pop() if len(nouns) == 1 else ""
                    enums[enum[1]] = ([], "") if enum[1] in enums else ([s.strip() for s in fields], meaning)
            for key, body, mappings, annotations in _methods(text):
                markers[key] = [
                    m
                    for m in annotations
                    if re.search("Expose|PermitAll|Public|LoginRequired|Authorize|Authenticated", m)
                ][:16]
                methods[key] = None if key in methods else body
                for route in mappings:
                    routes[route] = None if route in routes else key
    hints = []
    for (method, path), entry in sorted(routes.items()):
        if not entry or methods.get(entry) is None:
            continue
        branches, stores, seen = set(), set(), set()
        todo = [entry]
        while todo and len(seen) < 64:
            key = todo.pop()
            if key in seen or not (body := methods.get(key)):
                continue
            seen.add(key)
            branches.update(_BRANCH.findall(body))
            for owner, action in _CALL.findall(body):
                target = owner[0].upper() + owner[1:] if owner and owner != "this" else key[0]
                if target.endswith(("Service", "Repository", "Mapper", "Client", "Dao")):
                    stores.add(target)
                if (target, action) in methods:
                    todo.append((target, action))
        if re.fullmatch(r"/[a-zA-Z0-9_/-]{1,180}", path):
            domain, meaning = _domain(methods[entry], enums)
            hints.append(
                SourceHint(
                    service=service,
                    method=method,
                    path=path,
                    handler=entry[1],
                    markers=markers[entry],
                    domain=domain,
                    meaning=meaning,
                    stores=sorted(stores)[:32],
                    outcomes=sorted(branches)[:32],
                )
            )
    return hints


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--source", action="append", nargs=2, default=[], metavar=("SERVICE", "ZIP"))
    parser.add_argument("--events", type=Path, help="Sanitized event JSONL only")
    parser.add_argument("--snapshots", type=Path, help="Scoped sanitized search snapshots (JSONL)")
    parser.add_argument("--log-env")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    [grant] = json.loads(args.policy.read_text(encoding="utf-8-sig"))
    from app.qa_agent.business.snapshot_events import snapshots

    if any(p and p.stat().st_size > 5_000_000 for p in (args.events, args.snapshots)):
        raise ValueError("Log budget exceeded")
    observed = (
        snapshots(
            (json.loads(line) for line in args.snapshots.read_text(encoding="utf-8-sig").splitlines() if line.strip()),
            args.log_env,
        )
        if args.snapshots
        else []
    )
    evidence = Evidence(
        scope={k: grant[k] for k in ("project_id", "pack_slug", "version_id", "environment")},
        contracts={k: v["digest"] for k, v in grant["services"].items()},
        hints=[hint for service, archive in args.source for hint in extract(archive, service)],
        events=observed
        + (
            [
                Event.model_validate_json(line)
                for line in args.events.read_text(encoding="utf-8-sig").splitlines()
                if line.strip()
            ]
            if args.events
            else []
        ),
    )
    if any(item.service not in evidence.contracts for item in [*evidence.hints, *evidence.events]):
        raise ValueError("Unknown service")
    args.output.write_text(evidence.model_dump_json(), encoding="utf8")


if __name__ == "__main__":
    main()
