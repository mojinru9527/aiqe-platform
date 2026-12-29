"""Consume projected Discover rows in an operator-owned session, with no exported cookies."""

from datetime import datetime
import logging
import re
from urllib.parse import urlsplit

from app.qa_agent.business.live_logs import emit_stats, ingest


def methods(grant, service):
    routes = {}

    def add(path, verb):
        routes.setdefault(path, set()).add(verb)

    for path in grant.discovery.reads.get(service, []):
        add(path, "GET")
    for f in grant.flows:
        if f.service == service:
            add(f.listing, f.listing_method)
    for family in grant.families:
        if family.service == service:
            for name in [*family.members, *family.queries]:
                add(family.listing_prefix + name.lower(), family.listing_method)
    return {route: next(iter(verbs)) for route, verbs in routes.items() if len(verbs) == 1}


def ingest_rows(grant, service, rows):
    """One time, exact log environment, trace and message per visible row."""
    cfg = grant.discovery.streams[service]
    known = methods(grant, service)
    batch = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 4 or not all(type(v) is str for v in row):
            continue
        when, env, trace, msg = [v.strip() for v in row]
        if env != cfg.environment or len(msg) > 65536:
            continue
        try:
            if " @ " in when:
                ts = datetime.strptime(when, "%b %d, %Y @ %H:%M:%S.%f").astimezone()
            else:
                ts = datetime.fromisoformat(when.replace("Z", "+00:00"))
        except (ValueError, OverflowError):
            continue
        paths = set(re.findall(r"(?<![\w/.-])/[\w/-]+(?=[\s?'\"),;:\]]|$)", msg)) & known.keys()
        error = re.search(r"\b([A-Za-z]\w{1,56}(?:Exception|Error))\b", msg)
        if len(paths) != 1 or not error:
            continue
        path = paths.pop()
        verbs = set(re.findall(r"\b(GET|POST|PUT|PATCH|DELETE)\b", msg))
        if verbs and verbs != {known[path]}:
            continue
        batch.append(
            {
                "_index": cfg.index,
                "_source": {
                    "@timestamp": ts.isoformat(),
                    "fields": {"log_env": env},
                    "traceId": trace,
                    "url": {"path": path},
                    "http": {"request": {"method": known[path]}},
                    "error": {"type": error[1]},
                },
            }
        )
    return ingest(grant, service, batch)


def table_rows(page, view):
    if not page.get_by_text(view, exact=True).first.is_visible():
        return []
    rows = []
    for table in page.locator("table:visible").all()[:8]:
        headers = table.locator("thead th").all_inner_texts()
        if len(headers) < 4 or not all(
            name in label for name, label in zip(("fields.log_env", "traceId", "msg"), headers[-3:], strict=True)
        ):
            continue
        for row in table.locator("tbody tr:visible").all()[:250]:
            values = row.locator("td").all_inner_texts()
            if len(values) == len(headers):
                rows.append(values[-4:])
    return rows


def watch(grant, service, url):
    """Open a dedicated browser. The operator signs in interactively and enables auto-refresh."""
    from playwright.sync_api import sync_playwright, Error

    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username is not None
        or "discover" not in target.path + target.fragment
    ):
        raise ValueError("Expected a Discover HTTPS link")
    with sync_playwright() as pw:
        with pw.chromium.launch(headless=False) as browser:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded")
            cfg = grant.discovery.streams[service]
            while not page.is_closed():
                try:
                    active = urlsplit(page.url)
                    if (
                        active.scheme == "https"
                        and active.netloc == target.netloc
                        and "discover" in active.path + active.fragment
                    ):
                        rows = table_rows(page, cfg.index)
                        emit_stats(visible=len(rows), inserted=ingest_rows(grant, service, rows))
                    page.wait_for_timeout(5000)
                except Error:
                    if not page.is_closed():
                        logging.getLogger(__name__).warning("Waiting for the Discover view.")
                        page.wait_for_timeout(5000)
