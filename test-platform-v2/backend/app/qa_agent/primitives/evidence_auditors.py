"""Generic Fail-Closed Evidence Auditors (Media, Notifications, A11y, Translation, Batch Scope)."""

from __future__ import annotations

import re
from typing import Any


def audit_visible_media(
    images: list[dict[str, Any]] | None,
    *,
    pending_count: int | None = None,
    observation_timed_out: bool = False,
) -> dict[str, Any]:
    """Bind per-image states, separating loaded, failed, not_loaded, and timed_out."""
    if not isinstance(images, list):
        if pending_count == 0:
            return {
                "bound": False,
                "total_visible": 0,
                "loaded": 0,
                "failed": 0,
                "not_loaded": 0,
                "timed_out": 0,
                "observation_timed_out": observation_timed_out,
                "outcome": "PASS",
            }
        return {
            "bound": False,
            "total_visible": pending_count if isinstance(pending_count, int) and pending_count > 0 else 0,
            "loaded": 0,
            "failed": 0,
            "not_loaded": 0 if observation_timed_out else (pending_count or 0),
            "timed_out": (pending_count or 0) if observation_timed_out else 0,
            "observation_timed_out": observation_timed_out,
            "outcome": "BLOCKED",
        }

    counts = {"loaded": 0, "failed": 0, "not_loaded": 0, "offscreen_not_loaded": 0, "timed_out": 0}
    for entry in images:
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        in_viewport = entry.get("in_viewport", True)
        if status == "pending":
            status = "timed_out" if observation_timed_out else "not_loaded"
        if status == "not_loaded" and in_viewport is False:
            counts["offscreen_not_loaded"] += 1
        elif status in counts:
            counts[status] += 1
        elif entry.get("complete") is True and (entry.get("natural_width") or 0) > 0:
            counts["loaded"] += 1
        elif entry.get("complete") is True:
            counts["failed"] += 1
        elif in_viewport is False and not observation_timed_out:
            counts["offscreen_not_loaded"] += 1
        else:
            counts["timed_out" if observation_timed_out else "not_loaded"] += 1

    if counts["failed"] > 0:
        outcome = "FAIL"
    elif counts["timed_out"] > 0 or counts["not_loaded"] > 0 or pending_count not in (None, 0):
        outcome = "BLOCKED"
    else:
        outcome = "PASS"

    return {
        "bound": True,
        "total_visible": len(images),
        **counts,
        "observation_timed_out": observation_timed_out or counts["timed_out"] > 0,
        "outcome": outcome,
    }


def audit_notification_channel(
    delivery: dict[str, Any] | None,
    *,
    dom_toast_clicked: bool = False,
) -> dict[str, Any]:
    """Strictly separate OS/browser Notification clicks from in-page DOM toast clicks."""
    data = delivery if isinstance(delivery, dict) else {}
    matched = data.get("matched") if type(data.get("matched")) is int and data.get("matched") >= 0 else 0
    shown = data.get("shown") if type(data.get("shown")) is int and data.get("shown") >= 0 else 0
    trusted = (
        data.get("trusted_click")
        if type(data.get("trusted_click")) is int and data.get("trusted_click") >= 0
        else 0
    )
    verified = shown > 0 and trusted > 0
    return {
        "channel": "system_notification"
        if verified
        else "browser_notification_unclicked"
        if matched > 0
        else "dom_toast"
        if dom_toast_clicked
        else "none",
        "matched": matched,
        "shown": shown,
        "trusted_click": trusted,
        "dom_toast_clicked": bool(dom_toast_clicked),
        "system_notification_verified": verified,
    }


def audit_accessibility_phases(
    phase_snapshots: dict[str, Any],
    *,
    queue_perceived: bool | None = None,
    error_linked: bool | None = None,
    focus_preserved: bool | None = None,
    os_transcript: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit queue/error/correction A11y phases without masking failures or faking OS speech."""
    required = ("queue", "error", "correction")
    captured = [p for p in required if isinstance(phase_snapshots.get(p), dict)]
    transcript = os_transcript if isinstance(os_transcript, dict) else {}
    engine = transcript.get("engine")
    os_ok = (
        engine in ("nvda", "voiceover", "narrator", "orca")
        and transcript.get("os_sr_verified") is True
        and all(bool(transcript.get(p)) for p in required)
    )
    checks = {
        "queue_perceived": queue_perceived,
        "error_linked": error_linked,
        "focus_preserved": focus_preserved,
        "os_screen_reader_receipt": True if os_ok else None,
    }
    if False in checks.values():
        outcome = "FAIL"
    elif all(v is True for v in checks.values()):
        outcome = "PASS"
    else:
        outcome = "BLOCKED"
    return {
        "outcome": outcome,
        "checks": checks,
        "phases_captured": captured,
        "os_sr_verified": os_ok,
    }


def audit_translation_correspondence(
    *,
    expected_code: str,
    sent_code: str | None,
    source_text: str,
    incoming_internal: str,
    outbound_draft: str,
    outbound_preview: str,
    visitor_received: list[str],
    forbid_internal_pattern: str = r"[\u4e00-\u9fff]",
) -> dict[str, Any]:
    """Verify full source -> internal -> preview -> visitor receipt correspondence & zero internal leak."""
    target_ok = bool(sent_code and sent_code.lower() == expected_code.lower())
    exact_pair = bool(outbound_preview) and visitor_received == [source_text, outbound_preview]
    internal_leaked = any(t in visitor_received for t in (incoming_internal, outbound_draft) if t) or bool(
        re.search(forbid_internal_pattern, outbound_preview or "")
    )
    if internal_leaked or (sent_code and not target_ok):
        outcome = "FAIL"
    elif target_ok and exact_pair and bool(incoming_internal.strip()):
        outcome = "NEEDS_BILINGUAL_REVIEW"
    else:
        outcome = "BLOCKED"
    return {
        "outcome": outcome,
        "target_language_confirmed": target_ok,
        "received_exact_pair": exact_pair,
        "internal_leaked": internal_leaked,
        "bilingual_adjudication_required": True,
    }


def audit_review_bundle_separation(packets: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Ensure multi-client review packets never share proofs or evidence digests across clients."""
    seen_proofs: set[str] = set()
    seen_digests: set[str] = set()
    for client, pkt in packets.items():
        proof = str(pkt.get("proof") or "")
        sha = str(pkt.get("evidence_sha256") or "")
        if not proof or not sha or pkt.get("client") != client:
            return {"separated": False, "reason": f"invalid_packet_binding:{client}"}
        if proof in seen_proofs or sha in seen_digests:
            return {"separated": False, "reason": f"cross_client_evidence_collision:{client}"}
        seen_proofs.add(proof)
        seen_digests.add(sha)
    return {"separated": True, "clients": list(packets.keys()), "bilingual_adjudication_required": True}


def verify_batch_scope(
    batch_hash: str,
    receipt_batch_hash: str,
    planned_ids: list[str],
    receipt_ids: list[str],
) -> dict[str, Any]:
    """Block partial single-case reruns from overwriting full-batch release verdicts."""
    if not batch_hash or receipt_batch_hash != batch_hash:
        return {"valid": False, "reason": "batch_hash_mismatch"}
    missing = sorted(set(planned_ids) - set(receipt_ids))
    if missing:
        return {"valid": False, "reason": "partial_rerun_cannot_override_batch", "missing": missing}
    return {"valid": True, "reason": "full_batch_verified", "missing": []}
