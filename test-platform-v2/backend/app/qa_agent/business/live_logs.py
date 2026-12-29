"""Read-only companion for the log indices used by Kibana. No browser cookies or raw hits on disk."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.qa_agent.pack_loader import stable_digest


class Stream(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    index: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{1,95}\*?$")
    environment: str = Field(pattern=r"^[\w-]{1,32}$")
    cache: str
    endpoint: str = Field(default="", pattern=r"^https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?$")
    key_env: str = Field(default="", pattern=r"^QA_LOG_KEY_[A-Z0-9_]+$")
    legacy_message: bool = False


def namespace(grant, service):
    src = grant.discovery.streams[service]
    return stable_digest(
        [
            grant.project_id,
            grant.pack_slug,
            grant.version_id,
            grant.environment,
            grant.services[service].model_dump(),
            service,
            src.environment,
            src.index,
            src.endpoint,
        ]
    )


def correlation(grant, service, method, path, trace):
    if (
        not grant.discovery
        or service not in grant.discovery.streams
        or not isinstance(trace, str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{8,96}", trace)
    ):
        return None
    return stable_digest([namespace(grant, service), method, path, trace])


def _project(grant, service, hit):
    cfg = grant.discovery.streams[service]
    index = hit["_index"]
    if not (index.startswith(cfg.index[:-1]) if cfg.index.endswith("*") else index == cfg.index):
        return
    doc = hit["_source"]
    if doc["fields"]["log_env"] != cfg.environment:
        return
    when = datetime.fromisoformat(doc["@timestamp"].replace("Z", "+00:00"))
    if not when.tzinfo or not time.time() - 86400 <= when.timestamp() <= time.time() + 90:
        return
    method = doc.get("http", {}).get("request", {}).get("method")
    path = doc.get("url", {}).get("path")
    error = doc.get("error", {}).get("type")
    if cfg.legacy_message:
        message = str(doc.get("msg", ""))[:20000]
        if not error and (found := re.search(r"\b([A-Za-z]\w{1,56}(?:Exception|Error))\b", message)):
            error = found[1]
        if not path and (found := re.search(r"\bURI\s*:\s*(/[\w/-]+)(?=\s|$)", message)):
            path = found[1]
        if not method and (found := re.search(r"HTTP_METHOD\s*:\s*(GET|POST)\b", message)):
            method = found[1]
    if (
        method not in ("GET", "POST")
        or not isinstance(path, str)
        or not re.fullmatch(r"/[\w/-]{1,180}", path)
        or not isinstance(error, str)
        or not re.fullmatch(r"[A-Za-z][\w.]{1,70}(?:Exception|Error)", error)
    ):
        return
    key = correlation(grant, service, method, path, doc.get("traceId") or doc.get("trace", {}).get("id"))
    if key:
        return key, int(when.timestamp()), error.rsplit(".", 1)[-1]


def ingest(grant, service, hits):
    cfg = grant.discovery.streams[service]
    if not Path(cfg.cache).is_absolute() or len(hits) > 1000:
        raise ValueError("Invalid log batch")
    records = set()
    for hit in hits:
        try:
            if row := _project(grant, service, hit):
                records.add(row)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    with closing(sqlite3.connect(cfg.cache, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS fault (key TEXT, ts INTEGER, kind TEXT, PRIMARY KEY(key,ts,kind))")
        db.execute("DELETE FROM fault WHERE ts<?", (int(time.time()) - 86400,))
        before = db.total_changes
        db.executemany("INSERT OR IGNORE INTO fault VALUES (?,?,?)", sorted(records))
        return db.total_changes - before


def match(grant, item):
    service = item.get("stream")
    if not grant.discovery or service not in grant.discovery.streams or not item.get("correlation"):
        return []
    if item.get("namespace") != namespace(grant, service):
        return []
    cache = Path(grant.discovery.streams[service].cache)
    if not cache.is_absolute():
        return []
    try:
        with closing(sqlite3.connect(cache.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            kinds = db.execute(
                "SELECT DISTINCT kind FROM fault WHERE key=? AND abs(ts-?)<=180 AND ts>=? ORDER BY kind LIMIT 4",
                (item["correlation"], item["at"], int(time.time()) - 86400),
            )
            return [
                v for (v,) in kinds if isinstance(v, str) and re.fullmatch(r"[A-Za-z]\w{1,70}(?:Exception|Error)", v)
            ]
    except (sqlite3.Error, OSError, KeyError):
        return []


def collect(client, grant, service, start, end):
    cfg = grant.discovery.streams[service]
    if not cfg.endpoint or not cfg.key_env or not os.environ.get(cfg.key_env):
        raise ValueError("No operator log reader")
    fields = ["@timestamp", "fields.log_env", "traceId", "trace.id", "url.path", "http.request.method", "error.type"]
    if cfg.legacy_message:
        fields.append("msg")
    query = {
        "size": 1000,
        "track_total_hits": True,
        "_source": fields,
        "query": {
            "bool": {
                "filter": [
                    {"term": {"fields.log_env": cfg.environment}},
                    {"range": {"@timestamp": {"gte": start, "lte": end, "format": "epoch_millis"}}},
                ],
                "should": [
                    {"exists": {"field": f}} for f in (["error.type", "msg"] if cfg.legacy_message else ["error.type"])
                ],
                "minimum_should_match": 1,
            }
        },
    }
    with client.stream(
        "POST",
        cfg.endpoint + "/" + cfg.index + "/_search",
        json=query,
        headers={"Authorization": "ApiKey " + os.environ[cfg.key_env]},
        follow_redirects=False,
    ) as response:
        response.raise_for_status()
        buf = bytearray()
        for chunk in response.iter_bytes(65536):
            if len(buf) + len(chunk) > 8_000_000:
                raise ValueError("Search result exceeds budget")
            buf.extend(chunk)
    result = json.loads(buf)
    if result.get("timed_out") is not False or result["_shards"]["failed"] or result.get("terminated_early"):
        raise ValueError("Incomplete log search")
    hits = result["hits"]
    total = hits["total"]
    if total.get("relation") != "eq" or total["value"] != len(hits["hits"]):
        raise ValueError("Narrow the error index or collection window")
    return ingest(grant, service, hits["hits"])


def emit_stats(**counts: int) -> None:
    """Emit one machine-readable progress record per input or poll."""
    sys.stdout.write(json.dumps(counts) + "\n")
    sys.stdout.flush()


def main():
    from app.qa_agent.business.journeys import Policy

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--service", required=True)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--stdin", action="store_true")
    inputs.add_argument("--discover", help="Operator-provided Discover URL")
    inputs.add_argument("--rows", action="store_true", help="Read Discover cell arrays as JSON Lines")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    [raw] = json.loads(args.policy.read_text(encoding="utf-8-sig"))
    grant = Policy.model_validate(raw)
    if args.discover:
        from app.qa_agent.business.discover_reader import watch

        return watch(grant, args.service, args.discover)
    if args.stdin or args.rows:
        from app.qa_agent.business.discover_reader import ingest_rows

        insert = ingest_rows if args.rows else ingest
        for row in sys.stdin.buffer:
            if len(row) > 65536:
                raise ValueError("Record too large")
            emit_stats(inserted=insert(grant, args.service, [json.loads(row)]))
        return
    with httpx.Client(trust_env=False, timeout=8) as client:
        cursor = int(time.time() * 1000) - 120000
        while True:
            now = int(time.time() * 1000)
            try:
                added = collect(client, grant, args.service, cursor - 30000, now)
                emit_stats(inserted=added)
                cursor = now
            except (httpx.HTTPError, ValueError, KeyError, TypeError, sqlite3.Error):
                logging.getLogger(__name__).warning("Log collection incomplete. Cursor retained.")
                if args.once:
                    raise SystemExit(1) from None
            if args.once:
                return
            time.sleep(5)


if __name__ == "__main__":
    main()
