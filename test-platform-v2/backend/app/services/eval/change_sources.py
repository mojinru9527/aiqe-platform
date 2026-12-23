"""Immutable project Git ranges and offline OpenAPI snapshots. Never fetch user URLs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

METHODS = {"get", "post", "put", "delete", "patch", "head", "options", "trace"}
SHA = re.compile("[a-fA-F0-9]{40}")
MAX_SPEC = 2_000_000
CODE_SIGNALS = {
    "auth": re.compile(
        r"authorize|is_authenticated|@PreAuthorize|require_permission|checkPermission|verifyToken|Authorization:|hasRole\(",
        re.I,
    ),
    "payment": re.compile(r"refund|payment|wallet|checkout|balance\s*[-+]=|充值", re.I),
    "migration": re.compile(r"\b(drop|alter|truncate)\s+table\b|op\.drop_column|delete\s+from\b", re.I),
    "news": re.compile(r"/news/|list_visible|news_id|NewsService|sport_live_news_title", re.I),
    "search": re.compile(r"/search/|SearchService", re.I),
    "security": re.compile(r"tenant_id|secret_key|access_token|password_hash", re.I),
}


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def git_changes(project_id: int, base: str | None, head: str | None) -> dict:
    if base is None and head is None:
        return {"state": "missing"}
    root = os.getenv(f"QA_AGENT_GIT_ROOT_{project_id}")
    if not root or project_id <= 0:
        raise ValueError("未配置本项目只读 Git 仓库")
    if not SHA.fullmatch(base or "") or not SHA.fullmatch(head or ""):
        raise ValueError("请同时提供完整的 Git 基线及目标提交 SHA")
    assert base and head

    def git(*args: str) -> bytes:
        from threading import Timer

        try:
            with subprocess.Popen(
                ["git", "--no-replace-objects", "-C", root, *args],
                env={
                    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                    "GIT_NO_LAZY_FETCH": "1",
                    "GIT_TERMINAL_PROMPT": "0",
                },
                stderr=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
            ) as process:
                timer = Timer(12, process.kill)
                timer.start()
                try:
                    assert process.stdout
                    data = process.stdout.read(4_000_001)
                    if len(data) > 4_000_000:
                        process.kill()
                        raise ValueError("代码差异超过 4 MB，请拆分评估")
                    if process.wait():
                        raise ValueError("Git 仓库不可用或提交不在当前项目可达历史中")
                    return data
                finally:
                    timer.cancel()
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("项目 Git 仓库不可用") from exc

    if (
        not Path(root).is_absolute()
        or Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() != Path(root).resolve()
    ):
        raise ValueError("项目 Git 根目录不匹配")
    for sha in (base, head):
        if git("cat-file", "-t", sha).strip() != b"commit":
            raise ValueError("仅支持 Git 提交")
    git("merge-base", "--is-ancestor", head, "HEAD")
    git("merge-base", "--is-ancestor", base, head)
    data = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-status", "-z", base, head, "--")
    if len(data) > 256000 or data.count(b"\0") > 1000:
        raise ValueError("变更超过 500 个文件，请拆分评估")
    parts = data.decode().split("\0")[:-1]
    paths: list[dict] = []
    for status, name in zip(parts[::2], parts[1::2], strict=True):
        if not name.isprintable() or len(name) > 512:
            raise ValueError("不支持的 Git 路径")
        paths.append({"path": name, "change": status})
    patch = git(
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--unified=0",
        "--no-indent-heuristic",
        base,
        head,
        "--",
    )
    # Same diff ordering as --name-status. No raw lines or arbitrary identifiers in the snapshot.
    sections = re.split(rb"(?m)^diff --git ", patch)[1:]
    if len(sections) != len(paths):
        raise ValueError("代码差异无法与文件清单对应")
    for entry, section in zip(paths, sections, strict=True):
        lines = [
            line[1:]
            for line in section.split(b"\n")
            if line[:1] in (b"+", b"-") and not line.startswith((b"+++ ", b"--- "))
        ]
        code = b"\n".join(lines).decode("utf8", "replace")
        entry["signals"] = [tag for tag, pattern in CODE_SIGNALS.items() if pattern.search(code)]
        entry["changed_lines"] = len(lines)
    return dict(state="observed", base=base.lower(), head=head.lower(), files=paths)


def _refs(obj: object):
    if isinstance(obj, dict):
        if "$ref" in obj:
            yield obj["$ref"]
        for value in obj.values():
            yield from _refs(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _refs(value)


def _semantic(node, names=False):
    """Annotation-only edits do not change the contract. Property names remain significant."""
    if isinstance(node, list):
        return [_semantic(v, names) for v in node]
    if not isinstance(node, dict):
        return node
    return {
        k: _semantic(
            v,
            not names
            and k
            in {
                "properties",
                "headers",
                "schemas",
                "securitySchemes",
                "security",
                "mapping",
                "patternProperties",
                "$defs",
                "dependentSchemas",
                "links",
                "content",
                "callbacks",
                "variables",
            },
        )
        for k, v in node.items()
        if names or k not in {"description", "summary", "example", "examples", "externalDocs"}
    }


def _impact(old, new):
    """Only claim compatible additions when the rest of the operation is unchanged."""
    fields = []

    def walk(a, b, path):
        if len(fields) >= 64 or a == b:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b)):
                if len(fields) >= 64:
                    break
                subpath = [*path, k]
                if k not in a or k not in b:
                    fields.append((subpath, "+" if k in b else "-"))
                else:
                    walk(a[k], b[k], subpath)
        else:
            fields.append((path, "~"))

    walk(old, new, [])
    paths = [op + ".".join(path)[:320] for path, op in fields]
    kind = "review"
    if any(path and path[0] in {"security", "securitySchemes"} for path, _ in fields):
        kind = "authorization"
    elif any(
        path and (path[-1] in {"type", "required"} or ("properties" in path and op == "-")) for path, op in fields
    ):
        kind = "breaking_risk"
    elif 0 < len(fields) < 64 and all(op == "+" and len(path) >= 2 and path[-2] == "properties" for path, op in fields):
        kind = "additive"
    return dict(impact=kind, fields=paths)


def _operations(spec: dict) -> dict:
    paths = spec.get("paths")
    if not isinstance(paths, dict) or not str(spec.get("openapi", "")).startswith("3."):
        raise ValueError("需要完整 OpenAPI 3 JSON 文档")
    operations = {}
    # Compute each dependency once, even for recursive schemas.
    cache: dict[str, tuple[str, set[str]]] = {}
    budget = 100000
    for path, entry in paths.items():
        if (
            not path.isprintable()
            or not re.fullmatch(r"/[^?#]{0,299}", path)
            or not isinstance(entry, dict)
            or "$ref" in entry
        ):
            raise ValueError("不支持的接口路径或路径引用")
        for method in sorted(METHODS.intersection(entry)):
            op = entry[method]
            if not isinstance(op, dict) or not isinstance(op.get("responses"), dict):
                raise ValueError("缺少接口响应定义")
            effective = {
                **op,
                "security": op.get("security", spec.get("security", [])),
                "pathParameters": entry.get("parameters", []),
                "servers": op.get("servers", entry.get("servers", spec.get("servers", []))),
            }
            if effective["security"]:
                effective["securitySchemes"] = spec.get("components", {}).get("securitySchemes")
            pending = set(_refs(effective))
            linked = {}
            while pending:
                budget -= 1
                ref = pending.pop()
                if budget < 0 or not isinstance(ref, str) or not ref.startswith("#/components/"):
                    raise ValueError("接口引用超限或非本地 components 引用")
                if ref not in cache:
                    target = spec
                    for key in ref[2:].split("/"):
                        target = target[key.replace("~1", "/").replace("~0", "~")]
                    cache[ref] = digest(_semantic(target)), set(_refs(target))
                linked[ref] = cache[ref][0]
                pending.update(cache[ref][1] - linked.keys())
            operations[f"{method.upper()} {path}"] = {**_semantic(effective), "linkedSchemas": linked}
    return operations


def contracts(before: dict | None, after: dict | None) -> dict:
    if before is None and after is None:
        return {"state": "missing"}
    if before is None or after is None:
        raise ValueError("需要成对的接口基线和目标版本")
    try:
        if any(len(json.dumps(s, ensure_ascii=False).encode()) > MAX_SPEC for s in (before, after)):
            raise ValueError("单份接口文档超过 2 MB")
        old, new = _operations(before), _operations(after)
        changes = [
            {
                "endpoint": key,
                "change": "added" if key not in old else "removed" if key not in new else "modified",
                **(
                    _impact(old[key], new[key])
                    if key in old and key in new
                    else {"impact": "added" if key in new else "removed"}
                ),
            }
            for key in sorted(old.keys() | new.keys())
            if old.get(key) != new.get(key)
        ]
        if len(changes) > 500:
            raise ValueError("接口变更超过 500 项，请拆分评估")
        return dict(state="observed", before=digest(before), after=digest(after), changes=changes)
    except (AttributeError, KeyError, TypeError, RecursionError, IndexError) as exc:
        raise ValueError("接口文档结构异常或存在未解析的引用") from exc
