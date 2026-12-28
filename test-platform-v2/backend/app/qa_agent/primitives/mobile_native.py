"""Generic Mobile Native Observation Primitives (Android CDP + iOS Safari/WDA)."""

from __future__ import annotations

from typing import Any

from app.qa_agent.evidence_values import mapping_or_empty


def evaluate_mobile_keyboard_and_lifecycle(probe: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed evaluation of mobile IME, keyboard occlusion, rotation, and app background lifecycle.

    Strict invariants:
      - Browser tab visibility restore (`tab_restored`) NEVER certifies OS app background recovery.
      - Synthetic browser composition events (`native_candidate_verified=False`) NEVER certify native IME selection.
      - Any observed accidental send (`unsent=False`) immediately fails `candidate_no_accidental_send`.
    """
    data = probe if isinstance(probe, dict) else {}
    composition = mapping_or_empty(data.get("composition"))
    native_ime_ok = data.get("native_candidate_verified") is True
    unsent = composition.get("unsent")

    if unsent is False:
        candidate_verdict: bool | None = False
    elif native_ime_ok and unsent is True:
        candidate_verdict = True
    else:
        candidate_verdict = None

    keyboard_clear = data.get("keyboard_unobscured") if type(data.get("keyboard_unobscured")) is bool else None
    rotation_ok = data.get("rotated_layout") if type(data.get("rotated_layout")) is bool else None

    app_bg_flag = data.get("app_background_verified")
    if app_bg_flag is True:
        app_bg_verdict: bool | None = True
    elif app_bg_flag is False and data.get("app_lifecycle_attempted") is True:
        app_bg_verdict = False
    else:
        # Having only tab_restored=True stays None (fail-closed)
        app_bg_verdict = None

    checks = {
        "candidate_no_accidental_send": candidate_verdict,
        "keyboard_unobscured": keyboard_clear,
        "rotation_usable": rotation_ok,
        "app_background_recovered": app_bg_verdict,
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
        "tab_restored_only": bool(data.get("tab_restored") is True and app_bg_verdict is not True),
        "native_candidate_verified": native_ime_ok,
        "app_background_verified": app_bg_verdict is True,
    }
