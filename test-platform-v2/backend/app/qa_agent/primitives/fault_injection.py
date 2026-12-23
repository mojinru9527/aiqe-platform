"""Generic Page-Scoped Fault Injection Contracts & Anti-Substitution Guards."""

from __future__ import annotations

from typing import Any

ALLOWED_OFFLINE_MECHANISMS = frozenset(
    {"cdp_page_offline", "webkit_page_offline", "safari_frame_offline", "playwright_context_offline"}
)
ALLOWED_FAULT_MODES = frozenset({"page_offline", "ws_rate_limit", "http_error", "ticket_abort"})


def validate_fault_receipt(
    fault_mode: str,
    receipt: dict[str, Any],
    *,
    is_production: bool = False,
) -> dict[str, Any]:
    """Fail-closed validation of a fault-injection execution receipt.

    Guarantees:
      1. Production environments unconditionally forbid fault injection.
      2. `page_offline` NEVER accepts OS/device network edits or `ticket_abort` substitution.
      3. Restoration after fault teardown must be explicitly confirmed.
    """
    if is_production:
        return {"valid": False, "outcome": "BLOCKED", "reason": "PROD_FAULT_FORBIDDEN"}
    if fault_mode not in ALLOWED_FAULT_MODES:
        return {"valid": False, "outcome": "BLOCKED", "reason": f"unsupported_fault_mode:{fault_mode}"}
    if not isinstance(receipt, dict):
        return {"valid": False, "outcome": "BLOCKED", "reason": "missing_fault_receipt"}

    if fault_mode == "page_offline":
        mech = receipt.get("offline_mechanism")
        if receipt.get("device_network_modified") is True:
            return {"valid": False, "outcome": "FAIL", "reason": "device_network_modification_forbidden"}
        if receipt.get("ticket_fault_substituted") is True or mech == "ticket":
            return {"valid": False, "outcome": "FAIL", "reason": "ticket_fault_cannot_substitute_offline"}
        if mech not in ALLOWED_OFFLINE_MECHANISMS:
            return {"valid": False, "outcome": "BLOCKED", "reason": "unverified_offline_mechanism"}
        if not all(receipt.get(k) is True for k in ("page_offline_supported", "offline_verified", "restored_online")):
            return {"valid": False, "outcome": "BLOCKED", "reason": "incomplete_offline_lifecycle"}
        if receipt.get("pending_observed") is not True:
            return {"valid": False, "outcome": "BLOCKED", "reason": "pending_state_unobserved"}
        deliveries = receipt.get("delivery_count_after_restore")
        if deliveries != 1:
            return {
                "valid": False,
                "outcome": "FAIL" if type(deliveries) is int else "BLOCKED",
                "reason": "delivery_not_exactly_once",
            }
        return {"valid": True, "outcome": "PASS", "reason": "page_offline_verified"}

    if fault_mode == "ws_rate_limit":
        if receipt.get("local_injection_confirmed") is not True or receipt.get("leaked_to_server") is True:
            return {"valid": False, "outcome": "FAIL", "reason": "rate_limit_injection_invalid"}
        return {"valid": True, "outcome": "PASS", "reason": "ws_rate_limit_verified"}

    if fault_mode == "ticket_abort":
        if receipt.get("single_request_aborted") is not True or receipt.get("retry_succeeded") is not True:
            return {"valid": False, "outcome": "BLOCKED", "reason": "ticket_abort_incomplete"}
        return {"valid": True, "outcome": "PASS", "reason": "ticket_abort_verified"}

    # http_error
    if receipt.get("error_injected") is not True or receipt.get("recovered") is not True:
        return {"valid": False, "outcome": "BLOCKED", "reason": "http_error_recovery_incomplete"}
    return {"valid": True, "outcome": "PASS", "reason": "http_error_verified"}
