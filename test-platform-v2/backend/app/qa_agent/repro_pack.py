"""Full-Stack Evidence Repro Pack, Defect Fingerprint Deduplication & Playwright Repro Exporter.

100% project-agnostic. Guarantees:
1. `compute_defect_fingerprint` normalizes volatile UUIDs, timestamps, hex run tags, and dynamic IDs
   into deterministic SHA256 defect fingerprints for cross-run deduplication.
2. `deduplicate_defects` separates `new_defects` vs `duplicate_defects` (both cross-run and intra-run).
3. `export_playwright_repro_script` emits a standalone, syntactically valid Python Playwright script
   with all sensitive tokens/credentials/PII stripped via `evidence_redactor.redact`.
4. `build_fullstack_repro_pack` bundles redacted network/console/WS/self-heal/flaky/circuit-breaker
   evidence with deduplicated defects, runnable repro script, and a SHA256 `pack_proof`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any
from urllib.parse import urlsplit

from app.aiqe.services.evidence_redactor import redact, redact_result, redact_text
from app.qa_agent.pack_loader import stable_digest

_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_RUN_TAG_RE = re.compile(
    r"\b(?:QA\d+|orch|heal|run|batch|trace|req|sess)-[A-Za-z0-9_-]{4,}\b",
    re.IGNORECASE,
)
_LONG_HEX_RE = re.compile(r"\b[0-9a-f]{12,64}\b", re.IGNORECASE)
_EPOCH_RE = re.compile(r"\b1[6-9]\d{8,11}\b")
_KV_ID_RE = re.compile(
    r"\b(id|uid|user_id|order_id|article_id|ticket_id|match_id|seq|nonce|ts|timestamp)\s*([=:#])\s*[A-Za-z0-9_-]+",
    re.IGNORECASE,
)
_PATH_NUM_RE = re.compile(r"/\d+(?=/|$|\?)")
_LONG_NUM_RE = re.compile(r"\b\d{5,}\b")
_WS_RE = re.compile(r"\s+")


def normalize_volatile_tokens(text: str) -> str:
    """Strip run-specific UUIDs, timestamps, hex digests, run tags, and dynamic numeric IDs."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    cleaned = _UUID_RE.sub("<UUID>", raw)
    cleaned = _ISO_TS_RE.sub("<TS>", cleaned)
    cleaned = _RUN_TAG_RE.sub("<RUN_TAG>", cleaned)
    cleaned = _KV_ID_RE.sub(r"\1\2<ID>", cleaned)
    cleaned = _PATH_NUM_RE.sub("/<ID>", cleaned)
    cleaned = _EPOCH_RE.sub("<EPOCH>", cleaned)
    cleaned = _LONG_HEX_RE.sub("<HEX>", cleaned)
    cleaned = _LONG_NUM_RE.sub("<NUM>", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip().lower()
    return cleaned


def _normalize_endpoint(endpoint_or_url: str) -> str:
    raw = str(endpoint_or_url or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        parts = urlsplit(raw)
        path = parts.path or "/"
    else:
        path = raw.split("?", 1)[0]
    return normalize_volatile_tokens(path)


def compute_defect_fingerprint(
    *,
    pack_slug: str,
    target_ref: str = "",
    sub_goal_id: str = "",
    outcome: str = "FAIL",
    reason: str = "",
    summary: str = "",
    endpoint_or_url: str = "",
    selector: str = "",
    client_target: str = "",
) -> str:
    """Compute a deterministic SHA256 defect fingerprint stable across retries and runs."""
    canonical = {
        "pack_slug": str(pack_slug or "").strip().lower(),
        "target": normalize_volatile_tokens(target_ref or sub_goal_id),
        "outcome": str(outcome or "FAIL").strip().upper(),
        "reason": normalize_volatile_tokens(reason or summary),
        "endpoint": _normalize_endpoint(endpoint_or_url),
        "selector": normalize_volatile_tokens(selector),
        "client_target": str(client_target or "").strip().lower(),
    }
    return stable_digest(canonical)


def deduplicate_defects(
    new_findings: Sequence[dict[str, Any]],
    existing_fingerprints: Iterable[str] = (),
    *,
    pack_slug: str = "",
) -> dict[str, Any]:
    """Partition findings into `new_defects` and `duplicate_defects` using stable SHA256 fingerprints."""
    known = {str(fp).strip().lower() for fp in existing_fingerprints if str(fp).strip()}
    seen_in_batch: set[str] = set()
    new_defects: list[dict[str, Any]] = []
    duplicate_defects: list[dict[str, Any]] = []
    all_fps: list[str] = []

    for item in new_findings:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        fp = str(row.get("fingerprint") or "").strip().lower()
        if not fp:
            fp = compute_defect_fingerprint(
                pack_slug=str(row.get("pack_slug") or pack_slug),
                target_ref=str(row.get("target_ref") or ""),
                sub_goal_id=str(row.get("sub_goal_id") or ""),
                outcome=str(row.get("outcome") or "FAIL"),
                reason=str(row.get("reason") or ""),
                summary=str(row.get("summary") or ""),
                endpoint_or_url=str(row.get("endpoint") or row.get("url") or ""),
                selector=str(row.get("selector") or ""),
                client_target=str(row.get("client_target") or ""),
            )
            row["fingerprint"] = fp
        all_fps.append(fp)

        if fp in known or fp in seen_in_batch:
            row["dedup_status"] = "DUPLICATE"
            row["duplicate_source"] = "historical" if fp in known else "intra_run"
            duplicate_defects.append(row)
        else:
            seen_in_batch.add(fp)
            row["dedup_status"] = "NEW"
            new_defects.append(row)

    return {
        "total_findings": len(new_defects) + len(duplicate_defects),
        "new_count": len(new_defects),
        "duplicate_count": len(duplicate_defects),
        "new_defects": new_defects,
        "duplicate_defects": duplicate_defects,
        "fingerprints": sorted(set(all_fps)),
    }


def export_playwright_repro_script(
    pack_slug: str,
    target_url: str,
    steps: Sequence[dict[str, Any]],
    *,
    assertion_summary: str = "",
    viewport: tuple[int, int] = (1360, 860),
    known_secrets: Iterable[str] = (),
) -> str:
    """Export a standalone, redacted, syntactically valid Python Playwright reproduction script."""
    safe_pack = redact_text(str(pack_slug or "unknown-pack"))
    safe_url = str(redact(str(target_url or ""), field_name="url", known_secrets=known_secrets) or "")
    safe_summary = str(redact(str(assertion_summary or ""), field_name="summary", known_secrets=known_secrets) or "")
    safe_steps = redact(list(steps or []), known_secrets=known_secrets)
    width = max(320, int(viewport[0])) if len(viewport) >= 2 else 1360
    height = max(320, int(viewport[1])) if len(viewport) >= 2 else 860

    lines: list[str] = [
        '"""Standalone redacted Playwright reproduction script generated by AIQE Senior QA Agent."""',
        "from __future__ import annotations",
        "",
        "import json",
        "import sys",
        "from playwright.sync_api import sync_playwright",
        "",
        f"PACK_SLUG = {safe_pack!r}",
        f"TARGET_URL = {safe_url!r}",
        f"ASSERTION_SUMMARY = {safe_summary!r}",
        "",
        "",
        "def run_repro() -> dict:",
        "    console_errors: list[str] = []",
        "    http_errors: list[dict] = []",
        "    with sync_playwright() as p:",
        "        browser = p.chromium.launch(headless=True)",
        f"        context = browser.new_context(viewport={{'width': {width}, 'height': {height}}})",
        "        page = context.new_page()",
        "        page.on('console', lambda msg: console_errors.append(msg.text) if msg.type == 'error' else None)",
        "        page.on(",
        "            'response',",
        "            lambda resp: http_errors.append({'status': resp.status, 'url': resp.url})",
        "            if resp.status >= 400",
        "            else None,",
        "        )",
        "        if TARGET_URL:",
        "            page.goto(TARGET_URL, wait_until='domcontentloaded', timeout=30000)",
    ]

    for idx, raw_step in enumerate(safe_steps, start=1):
        if not isinstance(raw_step, dict):
            continue
        action = str(raw_step.get("action") or raw_step.get("primitive") or "observe").strip().lower()
        title = str(raw_step.get("title") or raw_step.get("step_id") or f"step-{idx}")
        selector = str(raw_step.get("selector") or raw_step.get("healed_selector") or "")
        step_url = str(raw_step.get("url") or "")
        value = str(raw_step.get("value") or "")
        lines.append(f"        # Step {idx}: {title.replace(chr(10), ' ')}")
        if action in ("navigate", "goto") and step_url:
            lines.append(f"        page.goto({step_url!r}, wait_until='domcontentloaded', timeout=30000)")
        elif action == "click" and selector:
            lines.append(f"        page.locator({selector!r}).first.click(timeout=15000)")
        elif action in ("fill", "type") and selector:
            lines.append(f"        page.locator({selector!r}).first.fill({value!r}, timeout=15000)")
        elif action in ("wait", "wait_for_selector", "interact") and selector:
            lines.append(f"        page.locator({selector!r}).first.wait_for(state='visible', timeout=15000)")
        elif action == "audit_images":
            lines.append(
                "        _img_audit = page.evaluate("
                "\"() => Array.from(document.querySelectorAll('img')).map(i => ({src: i.currentSrc || i.src, "
                "complete: i.complete, w: i.naturalWidth}))\")"
            )
            lines.append("        assert isinstance(_img_audit, list)")
        else:
            lines.append(f"        # Non-DOM or diagnostic step recorded: action={action!r}")

    lines.extend(
        [
            "        result = {",
            "            'pack_slug': PACK_SLUG,",
            "            'final_url': page.url,",
            "            'assertion_summary': ASSERTION_SUMMARY,",
            "            'console_errors': console_errors,",
            "            'http_errors': http_errors,",
            "        }",
            "        browser.close()",
            "        return result",
            "",
            "",
            "if __name__ == '__main__':",
            "    sys.stdout.write(json.dumps(run_repro(), ensure_ascii=False, indent=2))",
            "",
        ]
    )
    return "\n".join(lines)


def _extract_report_steps(session_report: dict[str, Any]) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for goal_row in session_report.get("sub_goal_results") or []:
        if not isinstance(goal_row, dict):
            continue
        ev = goal_row.get("evidence") if isinstance(goal_row.get("evidence"), dict) else {}
        clients = ev.get("clients") if isinstance(ev.get("clients"), dict) else None
        containers = list(clients.values()) if clients else [ev]
        for container in containers:
            if not isinstance(container, dict):
                continue
            for st in container.get("steps") or []:
                if not isinstance(st, dict):
                    continue
                st_ev = st.get("evidence") if isinstance(st.get("evidence"), dict) else {}
                heal = st_ev.get("self_heal") if isinstance(st_ev.get("self_heal"), dict) else {}
                collected.append(
                    {
                        "step_id": st.get("step_id", ""),
                        "action": st.get("primitive", "observe"),
                        "title": st.get("title") or st.get("step_id") or goal_row.get("title", ""),
                        "selector": heal.get("new_selector") or st_ev.get("selector", ""),
                        "url": st_ev.get("url", ""),
                        "outcome": st.get("outcome", ""),
                    }
                )
    return collected


def build_fullstack_repro_pack(
    session_report: dict[str, Any],
    *,
    target_url: str = "",
    steps: Sequence[dict[str, Any]] | None = None,
    network_events: Sequence[dict[str, Any]] | None = None,
    console_errors: Sequence[Any] | None = None,
    ws_frames: Sequence[dict[str, Any]] | None = None,
    self_heal_events: Sequence[dict[str, Any]] | None = None,
    flaky_events: Sequence[dict[str, Any]] | None = None,
    circuit_breaker_state: dict[str, Any] | None = None,
    existing_fingerprints: Iterable[str] = (),
    known_secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """Assemble a redacted, sealed full-stack evidence repro pack with deduplicated defects."""
    pack_slug = str(session_report.get("pack_slug") or "")
    resilience = session_report.get("resilience") if isinstance(session_report.get("resilience"), dict) else {}

    eff_self_heal = list(
        self_heal_events if self_heal_events is not None else (resilience.get("self_heal_events") or [])
    )
    eff_flaky = list(flaky_events if flaky_events is not None else (resilience.get("flaky_events") or []))
    eff_cb = circuit_breaker_state if circuit_breaker_state is not None else resilience.get("circuit_breaker")
    eff_steps = list(steps) if steps is not None else _extract_report_steps(session_report)

    raw_findings = list(session_report.get("findings") or [])
    dedup = deduplicate_defects(raw_findings, existing_fingerprints, pack_slug=pack_slug)

    assertion_summary = "; ".join(
        str(d.get("summary") or d.get("reason") or "")
        for d in dedup["new_defects"][:3]
        if isinstance(d, dict)
    )
    repro_script = export_playwright_repro_script(
        pack_slug=pack_slug,
        target_url=target_url,
        steps=eff_steps,
        assertion_summary=assertion_summary,
        known_secrets=known_secrets,
    )

    sensitive_payload = {
        "target_url": target_url,
        "deduplication": dedup,
        "evidence": {
            "network_events": list(network_events or []),
            "console_errors": list(console_errors or []),
            "ws_frames": list(ws_frames or []),
        },
        "resilience_audit": {
            "self_heal_events": eff_self_heal,
            "flaky_events": eff_flaky,
            "circuit_breaker": eff_cb,
            "review_required": bool(eff_self_heal or eff_flaky),
        },
        "playwright_repro_script": repro_script,
    }
    redaction = redact_result(sensitive_payload, known_secrets=known_secrets)
    safe_pack: dict[str, Any] = {
        "schema_version": "repro_pack/v1",
        "session_id": str(session_report.get("session_id") or ""),
        "pack_slug": pack_slug,
        "environment": str(session_report.get("environment") or ""),
        "plan_digest": str(session_report.get("plan_digest") or ""),
        "release_verdict": str(session_report.get("release_verdict") or "NEEDS_INFO"),
        **dict(redaction.value),
        "redaction": {
            "redacted": redaction.redacted,
            "redacted_field_count": len(redaction.redacted_fields),
            "redacted_fields": redaction.redacted_fields,
        },
    }
    safe_pack["pack_proof"] = stable_digest(safe_pack)
    return safe_pack
