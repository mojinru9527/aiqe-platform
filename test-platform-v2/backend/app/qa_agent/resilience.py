"""Flaky Auto-Discrimination & Environment Circuit Breaker (100% project-agnostic).

Guarantees:
1. Mutating steps (`is_mutating=True`) NEVER retry (`effective_retries=0`) to prevent duplicate side effects.
2. Read-only steps that fail initially and pass on isolated retry are explicitly classified `FLAKY`
   (`flaky=True`, `review_required=True`) — never silently masked as clean `STABLE_PASS`.
3. Fatal infrastructure/auth failures (`502/503/504`, `ERR_CONNECTION_REFUSED`, `DNS_FAILURE`,
   `AUTH_SESSION_EXPIRED`, `TIMEOUT_INFRA`) feed `CircuitBreaker`; once open, remaining steps
   short-circuit immediately as `BLOCKED` (`CIRCUIT_BREAKER_OPEN:...`) instead of false `FAIL`s.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from app.qa_agent.evidence_values import mapping_or_empty

FlakyClassification = Literal[
    "STABLE_PASS",
    "DETERMINISTIC_FAIL",
    "FLAKY",
    "INFRA_BLOCKED",
    "BLOCKED",
]
InfraCategory = Literal[
    "NONE",
    "HTTP_5XX_GATEWAY",
    "CONNECTION_REFUSED",
    "DNS_FAILURE",
    "AUTH_SESSION_EXPIRED",
    "TIMEOUT_INFRA",
]

_INFRA_STATUS_CODES = frozenset({502, 503, 504})

_INFRA_PATTERNS: tuple[tuple[InfraCategory, re.Pattern[str]], ...] = (
    (
        "HTTP_5XX_GATEWAY",
        re.compile(
            r"(?:\b(?:http|status(?:_code)?)\s*[=:]?\s*(?:502|503|504)\b|"
            r"\b(?:502\s+bad\s+gateway|503\s+service\s+unavailable|504\s+gateway\s+timeout)\b|"
            r"\bHTTP_(?:502|503|504)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "CONNECTION_REFUSED",
        re.compile(
            r"(?:ERR_CONNECTION_REFUSED|ECONNREFUSED|ConnectionRefusedError|"
            r"connection\s+refused|connection\s+reset\s+by\s+peer)",
            re.IGNORECASE,
        ),
    ),
    (
        "DNS_FAILURE",
        re.compile(
            r"(?:DNS_FAILURE|ERR_NAME_NOT_RESOLVED|ENOTFOUND|NXDOMAIN|getaddrinfo\s+failed|name\s+or\s+service\s+not\s+known)",
            re.IGNORECASE,
        ),
    ),
    (
        "AUTH_SESSION_EXPIRED",
        re.compile(
            r"(?:AUTH_SESSION_EXPIRED|SESSION_EXPIRED|TOKEN_EXPIRED|auth\s+session\s+expired|sso\s+session\s+expired)",
            re.IGNORECASE,
        ),
    ),
    (
        "TIMEOUT_INFRA",
        re.compile(
            r"(?:TIMEOUT_INFRA|ERR_TIMED_OUT|ERR_CONNECTION_TIMED_OUT|"
            r"ConnectTimeout|ReadTimeout|TimeoutError|gateway\s+timeout)",
            re.IGNORECASE,
        ),
    ),
)


def classify_infra_failure(
    *,
    reason: str = "",
    status_code: int | None = None,
    error: BaseException | None = None,
) -> tuple[bool, InfraCategory, str]:
    """Identify fatal infrastructure/environment/auth failures vs real product defects."""
    if status_code in _INFRA_STATUS_CODES:
        return True, "HTTP_5XX_GATEWAY", reason or f"HTTP_{status_code}"

    if isinstance(error, ConnectionRefusedError):
        return True, "CONNECTION_REFUSED", reason or str(error) or "ERR_CONNECTION_REFUSED"
    if isinstance(error, TimeoutError):
        return True, "TIMEOUT_INFRA", reason or str(error) or "TIMEOUT_INFRA"

    combined = " ".join(
        part for part in (reason, type(error).__name__ if error else "", str(error) if error else "") if part
    )
    if combined:
        for category, pattern in _INFRA_PATTERNS:
            if pattern.search(combined):
                return True, category, reason or combined[:180]
    return False, "NONE", ""


class CircuitBreaker:
    """Environment/infrastructure circuit breaker preventing false product FAIL cascades."""

    def __init__(self, *, failure_threshold: int = 2, name: str = "environment") -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        self.name = name
        self.failure_threshold = int(failure_threshold)
        self.state: Literal["CLOSED", "OPEN"] = "CLOSED"
        self.consecutive_infra_failures: int = 0
        self.total_infra_failures: int = 0
        self.tripped_reason: str = ""
        self.tripped_category: InfraCategory = "NONE"
        self.short_circuited_steps: list[str] = []
        self.events: list[dict[str, Any]] = []

    def is_open(self) -> bool:
        return self.state == "OPEN"

    def reset(self) -> None:
        self.state = "CLOSED"
        self.consecutive_infra_failures = 0
        self.tripped_reason = ""
        self.tripped_category = "NONE"

    def record_success(self) -> None:
        if self.state == "CLOSED":
            self.consecutive_infra_failures = 0

    def record_infra_failure(
        self,
        *,
        step_id: str,
        category: InfraCategory,
        reason: str,
    ) -> bool:
        self.total_infra_failures += 1
        self.consecutive_infra_failures += 1
        self.events.append(
            {
                "step_id": step_id,
                "category": category,
                "reason": reason[:180],
                "consecutive": self.consecutive_infra_failures,
            }
        )
        if self.state == "CLOSED" and self.consecutive_infra_failures >= self.failure_threshold:
            self.state = "OPEN"
            self.tripped_category = category
            self.tripped_reason = f"CIRCUIT_BREAKER_OPEN:{category}:{reason[:120]}"
        return self.is_open()

    def short_circuit_response(self, step_id: str = "") -> dict[str, Any]:
        if step_id:
            self.short_circuited_steps.append(step_id)
        reason = self.tripped_reason or "CIRCUIT_BREAKER_OPEN:INFRA"
        return {
            "step_id": step_id,
            "outcome": "BLOCKED",
            "classification": "INFRA_BLOCKED",
            "infra_category": self.tripped_category,
            "reason": reason,
            "attempts": 0,
            "attempt_history": [],
            "flaky": False,
            "mutating_retry_suppressed": False,
            "circuit_breaker_tripped": True,
            "evidence": {},
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "failure_threshold": self.failure_threshold,
            "consecutive_infra_failures": self.consecutive_infra_failures,
            "total_infra_failures": self.total_infra_failures,
            "tripped_category": self.tripped_category,
            "tripped_reason": self.tripped_reason,
            "short_circuited_count": len(self.short_circuited_steps),
            "short_circuited_steps": list(self.short_circuited_steps),
            "events": list(self.events),
        }


async def _invoke_step_fn(
    fn: Callable[..., Awaitable[dict[str, Any]]],
    attempt: int,
) -> dict[str, Any]:
    sig = inspect.signature(fn)
    positional = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    if positional or has_varargs:
        return await fn(attempt)
    return await fn()


def _extract_status_code(res: dict[str, Any]) -> int | None:
    for container in (res, mapping_or_empty(res.get("evidence"))):
        raw = container.get("status_code")
        if isinstance(raw, int):
            return raw
    return None


async def run_with_flaky_discrimination(
    fn: Callable[..., Awaitable[dict[str, Any]]],
    *,
    step_id: str = "",
    max_retries: int = 2,
    is_mutating: bool = False,
    circuit_breaker: CircuitBreaker | None = None,
) -> dict[str, Any]:
    """Run a step with isolated flaky discrimination and circuit-breaker protection.

    Safety invariants:
    - If `circuit_breaker` is OPEN, short-circuit as `BLOCKED` (`INFRA_BLOCKED`) with 0 attempts.
    - If `is_mutating=True`, `effective_retries` is strictly 0 (never retry mutating operations).
    - A step that fails initially and passes on retry is stamped `classification="FLAKY"`,
      `flaky=True`, `review_required=True` (never disguised as `STABLE_PASS`).
    """
    if circuit_breaker is not None and circuit_breaker.is_open():
        return circuit_breaker.short_circuit_response(step_id)

    effective_retries = 0 if is_mutating else max(0, int(max_retries))
    mutating_retry_suppressed = bool(is_mutating and max_retries > 0)
    max_attempts = 1 + effective_retries
    attempt_history: list[dict[str, Any]] = []
    first_failure_reason = ""
    last_result: dict[str, Any] = {}

    for attempt in range(1, max_attempts + 1):
        try:
            raw_res = await _invoke_step_fn(fn, attempt)
            res = dict(raw_res) if isinstance(raw_res, dict) else {"outcome": "BLOCKED", "reason": "invalid_result"}
            exc: BaseException | None = None
        except Exception as err:
            exc = err
            res = {
                "outcome": "BLOCKED",
                "reason": f"{type(err).__name__}:{err}",
                "evidence": {},
            }

        outcome = str(res.get("outcome") or "BLOCKED")
        if outcome not in ("PASS", "FAIL", "BLOCKED"):
            outcome = "BLOCKED"
        reason = str(res.get("reason") or "")
        status_code = _extract_status_code(res)

        is_infra = False
        infra_cat: InfraCategory = "NONE"
        infra_msg = ""
        if exc is not None or outcome != "PASS":
            is_infra, infra_cat, infra_msg = classify_infra_failure(
                reason=reason,
                status_code=status_code,
                error=exc,
            )
        attempt_history.append(
            {
                "attempt": attempt,
                "outcome": "BLOCKED" if is_infra else outcome,
                "reason": infra_msg if is_infra else reason,
                "infra_category": infra_cat,
            }
        )
        last_result = res

        if is_infra:
            if not first_failure_reason:
                first_failure_reason = infra_msg or reason or infra_cat
            tripped = False
            if circuit_breaker is not None:
                tripped = circuit_breaker.record_infra_failure(
                    step_id=step_id,
                    category=infra_cat,
                    reason=infra_msg or reason or infra_cat,
                )
            if tripped or attempt >= max_attempts:
                return {
                    **res,
                    "step_id": step_id or res.get("step_id", ""),
                    "outcome": "BLOCKED",
                    "classification": "INFRA_BLOCKED",
                    "infra_category": infra_cat,
                    "reason": (
                        circuit_breaker.tripped_reason
                        if (circuit_breaker is not None and circuit_breaker.is_open())
                        else (infra_msg or reason or infra_cat)
                    ),
                    "attempts": len(attempt_history),
                    "attempt_history": attempt_history,
                    "flaky": False,
                    "mutating_retry_suppressed": mutating_retry_suppressed,
                    "circuit_breaker_tripped": bool(circuit_breaker and circuit_breaker.is_open()),
                }
            continue

        if outcome == "PASS":
            if circuit_breaker is not None:
                circuit_breaker.record_success()
            if attempt == 1:
                return {
                    **res,
                    "step_id": step_id or res.get("step_id", ""),
                    "outcome": "PASS",
                    "classification": "STABLE_PASS",
                    "attempts": 1,
                    "attempt_history": attempt_history,
                    "flaky": False,
                    "mutating_retry_suppressed": mutating_retry_suppressed,
                    "circuit_breaker_tripped": False,
                }
            return {
                **res,
                "step_id": step_id or res.get("step_id", ""),
                "outcome": "PASS",
                "classification": "FLAKY",
                "flaky": True,
                "flaky_reason": first_failure_reason,
                "review_required": True,
                "attempts": len(attempt_history),
                "attempt_history": attempt_history,
                "mutating_retry_suppressed": mutating_retry_suppressed,
                "circuit_breaker_tripped": False,
            }

        if outcome == "FAIL":
            if circuit_breaker is not None:
                circuit_breaker.record_success()
            if not first_failure_reason:
                first_failure_reason = reason or "assertion_failed"
            if attempt >= max_attempts:
                return {
                    **res,
                    "step_id": step_id or res.get("step_id", ""),
                    "outcome": "FAIL",
                    "classification": "DETERMINISTIC_FAIL",
                    "reason": reason or first_failure_reason,
                    "attempts": len(attempt_history),
                    "attempt_history": attempt_history,
                    "flaky": False,
                    "mutating_retry_suppressed": mutating_retry_suppressed,
                    "circuit_breaker_tripped": False,
                }
            continue

        # Non-infra BLOCKED (e.g. policy gate or missing primitive binding) — do not retry
        return {
            **res,
            "step_id": step_id or res.get("step_id", ""),
            "outcome": "BLOCKED",
            "classification": "BLOCKED",
            "reason": reason,
            "attempts": len(attempt_history),
            "attempt_history": attempt_history,
            "flaky": False,
            "mutating_retry_suppressed": mutating_retry_suppressed,
            "circuit_breaker_tripped": False,
        }

    return {
        **last_result,
        "step_id": step_id,
        "outcome": "BLOCKED",
        "classification": "BLOCKED",
        "attempts": len(attempt_history),
        "attempt_history": attempt_history,
        "flaky": False,
        "mutating_retry_suppressed": mutating_retry_suppressed,
        "circuit_breaker_tripped": False,
    }
