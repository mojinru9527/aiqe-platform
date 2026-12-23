"""Production Dual-Mode Write Policy & Controlled Canary Zero-Residue Reconciliation.

Upgrades production safety from a rigid binary block to a dual-mode policy:
- `STRICT_READONLY` (default, 100% backward compatible): all production writes blocked.
- `CONTROLLED_CANARY`: permits strictly isolated canary writes on production ONLY when
  ALL 4 mandatory backend guardrails pass:
  1. Canary-owned actor whitelist (`canary_owned: true` in `actors.yaml` / `auth_profiles`).
  2. Mandatory isolated data tag `[QA-CANARY-<run_id>]` in every write payload, with
     cleanup/delete strictly scoped to `created_ids` created by this run.
  3. Baseline snapshot -> mandatory `finally` cleanup (PASS or FAIL) -> post-cleanup
     independent read probe proving `canary_account_residue == 0` and intact non-QA baseline;
     otherwise forces `RESIDUE_DETECTED` and blocks release sign-off.
  4. Explicit human confirmation (`human_confirmed=True`), zero write retries (`max_retries=0`),
     and permanent hard lock on financial/destructive `denied_paths`.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.schema import ProjectPackConfig

PERMANENT_FINANCIAL_DENIED_PATHS: tuple[str, ...] = (
    "/pay",
    "/payment",
    "/recharge",
    "/withdraw",
    "/refund",
    "/transfer",
    "/drop",
    "/billing",
    "/settlement",
)

CanaryStatus = Literal["CLEAN_PASS", "CLEAN_AFTER_FAILURE", "RESIDUE_DETECTED", "BLOCKED"]


def format_canary_tag(run_id: str) -> str:
    clean = (run_id or "").strip()
    if not clean:
        raise ValueError("run_id must be non-empty for canary isolation tag")
    return f"[QA-CANARY-{clean}]"


def payload_contains_canary_tag(payload: Any, run_id: str) -> bool:
    """Recursively verify that a write payload contains `[QA-CANARY-<run_id>]`."""
    tag = format_canary_tag(run_id)
    if isinstance(payload, str):
        return tag in payload
    if isinstance(payload, dict):
        return any(payload_contains_canary_tag(v, run_id) for v in payload.values())
    if isinstance(payload, (list, tuple, set)):
        return any(payload_contains_canary_tag(item, run_id) for item in payload)
    return False


def validate_canary_cleanup_targets(target_ids: Sequence[str], created_ids: Sequence[str]) -> list[str]:
    """Ensure cleanup actions ONLY touch IDs created during the current canary run."""
    allowed = {str(i) for i in created_ids if str(i)}
    untracked = [str(tid) for tid in target_ids if str(tid) not in allowed]
    if untracked:
        raise PermissionError(
            f"CANARY_CLEANUP_TARGET_UNTRACKED: cleanup attempted on IDs not created in this run: {untracked}"
        )
    return [str(tid) for tid in target_ids]


class CanarySnapshot(BaseModel):
    """Independent read-probe snapshot of a collection before write and after cleanup."""

    total_count: int = Field(ge=0)
    canary_account_count: int = Field(ge=0)
    canary_ids: list[str] = Field(default_factory=list)
    non_canary_ids: list[str] = Field(default_factory=list)
    captured_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class CanaryGuardrailDecision(BaseModel):
    allowed: bool
    mode: Literal["STRICT_READONLY", "CONTROLLED_CANARY"] = "STRICT_READONLY"
    violations: list[str] = Field(default_factory=list)
    canary_tag: str = ""


class CanaryReconciliationReport(BaseModel):
    """Auditable reconciliation report proving zero production residue after canary execution."""

    run_id: str
    pack_slug: str
    environment: str
    actor_id: str
    canary_tag: str
    status: CanaryStatus
    write_outcome: Literal["PASS", "FAIL", "BLOCKED"]
    cleanup_executed: bool = False
    cleanup_succeeded: bool = False
    zero_residue_verified: bool = False
    release_blocked: bool = False
    created_ids: list[str] = Field(default_factory=list)
    cleaned_ids: list[str] = Field(default_factory=list)
    remaining_created_ids: list[str] = Field(default_factory=list)
    canary_account_residue: int = 0
    non_canary_baseline_intact: bool = True
    baseline_snapshot: CanarySnapshot | None = None
    after_snapshot: CanarySnapshot | None = None
    error_detail: str = ""
    blocking_reasons: list[str] = Field(default_factory=list)
    reconciliation_proof: str = ""


def _actor_is_canary_owned(pack: ProjectPackConfig, actor_id: str) -> bool:
    clean = (actor_id or "").strip()
    if not clean:
        return False
    actor = pack.actors.get(clean)
    if actor is not None and actor.canary_owned:
        return True
    auth = pack.auth_profiles.get(clean)
    if auth is not None and auth.canary_owned:
        return True
    return False


def _find_denied_path_hit(url: str, extra_denied: Sequence[str]) -> str | None:
    path = (urlsplit((url or "").strip()).path or "").lower()
    merged = tuple(dict.fromkeys([*PERMANENT_FINANCIAL_DENIED_PATHS, *(p.lower() for p in extra_denied if p)]))
    for token in merged:
        if token and token in path:
            return token
    return None


def validate_prod_canary_guardrails(
    pack: ProjectPackConfig,
    *,
    environment: str,
    run_id: str,
    actor_id: str,
    payload: Any,
    human_confirmed: bool,
    max_retries: int = 0,
    target_urls: Sequence[str] = (),
) -> CanaryGuardrailDecision:
    """Enforce all 4 mandatory production canary guardrails fail-closed."""
    env = pack.environments.get(environment)
    if env is None:
        return CanaryGuardrailDecision(
            allowed=False,
            violations=[f"UNKNOWN_ENVIRONMENT: environment {environment!r} is not declared"],
        )

    effective_mode = env.prod_write_mode
    violations: list[str] = []

    if env.is_production and effective_mode != "CONTROLLED_CANARY":
        violations.append(
            "PROD_STRICT_READONLY: production environment is in STRICT_READONLY mode; writes are forbidden"
        )

    # Guardrail 1: Canary-owned test actor whitelist
    if not _actor_is_canary_owned(pack, actor_id):
        violations.append(
            f"CANARY_ACTOR_NOT_OWNED: actor {actor_id!r} must declare canary_owned=true in actors.yaml"
        )

    # Guardrail 2: Mandatory isolated data tag `[QA-CANARY-<run_id>]`
    canary_tag = ""
    try:
        canary_tag = format_canary_tag(run_id)
        if not payload_contains_canary_tag(payload, run_id):
            violations.append(
                f"CANARY_TAG_MISSING: write payload must include isolation tag '{canary_tag}'"
            )
    except ValueError as exc:
        violations.append(f"CANARY_RUN_ID_INVALID: {exc}")

    # Guardrail 4: Human secondary confirmation + zero write retries + permanent denied paths
    if not human_confirmed:
        violations.append("CANARY_HUMAN_CONFIRM_REQUIRED: human_confirmed=True is mandatory for production canary writes")
    if int(max_retries) != 0:
        violations.append(f"CANARY_WRITE_RETRY_FORBIDDEN: max_retries must be 0 for production writes (got {max_retries})")

    for url in target_urls:
        hit = _find_denied_path_hit(url, pack.target_boundary.denied_paths)
        if hit:
            violations.append(f"CANARY_DENIED_PATH_LOCKED: URL {url!r} hits permanently locked path '{hit}'")

    return CanaryGuardrailDecision(
        allowed=not violations,
        mode=effective_mode,
        violations=violations,
        canary_tag=canary_tag,
    )


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class ProdCanaryOrchestrator:
    """Executes controlled production canary writes with mandatory cleanup & zero-residue probe."""

    async def execute(
        self,
        pack: ProjectPackConfig,
        *,
        environment: str,
        run_id: str,
        actor_id: str,
        payload: Any,
        human_confirmed: bool,
        read_probe: Callable[[], CanarySnapshot | Awaitable[CanarySnapshot]],
        write_action: Callable[[str, Any], Sequence[str] | dict[str, Any] | Awaitable[Any]],
        cleanup_action: Callable[[list[str]], Any | Awaitable[Any]],
        verify_action: Callable[[list[str]], bool | dict[str, Any] | Awaitable[Any]] | None = None,
        max_retries: int = 0,
        target_urls: Sequence[str] = (),
    ) -> CanaryReconciliationReport:
        guard = validate_prod_canary_guardrails(
            pack,
            environment=environment,
            run_id=run_id,
            actor_id=actor_id,
            payload=payload,
            human_confirmed=human_confirmed,
            max_retries=max_retries,
            target_urls=target_urls,
        )
        if not guard.allowed:
            return self._seal(
                CanaryReconciliationReport(
                    run_id=run_id,
                    pack_slug=pack.slug,
                    environment=environment,
                    actor_id=actor_id,
                    canary_tag=guard.canary_tag,
                    status="BLOCKED",
                    write_outcome="BLOCKED",
                    zero_residue_verified=False,
                    release_blocked=True,
                    blocking_reasons=list(guard.violations),
                    error_detail="; ".join(guard.violations),
                )
            )

        baseline: CanarySnapshot = await _maybe_await(read_probe())
        created_ids: list[str] = []
        cleaned_ids: list[str] = []
        write_outcome: Literal["PASS", "FAIL", "BLOCKED"] = "PASS"
        error_parts: list[str] = []
        cleanup_executed = False
        cleanup_succeeded = False

        try:
            write_res = await _maybe_await(write_action(guard.canary_tag, payload))
            if isinstance(write_res, dict):
                raw_ids = write_res.get("created_ids") or []
                created_ids.extend(str(i) for i in raw_ids if str(i))
                if write_res.get("outcome") == "FAIL":
                    write_outcome = "FAIL"
                    error_parts.append(str(write_res.get("error") or "write_action reported FAIL"))
            elif isinstance(write_res, (list, tuple, set)):
                created_ids.extend(str(i) for i in write_res if str(i))
            if write_outcome == "PASS" and verify_action is not None:
                v_res = await _maybe_await(verify_action(list(created_ids)))
                if v_res is False or (isinstance(v_res, dict) and v_res.get("ok") is False):
                    write_outcome = "FAIL"
                    error_parts.append("verify_action failed")
        except Exception as exc:
            write_outcome = "FAIL"
            # Preserve any created_ids attached to exception for guaranteed cleanup
            attached = getattr(exc, "created_ids", None)
            if isinstance(attached, (list, tuple, set)):
                created_ids.extend(str(i) for i in attached if str(i) and str(i) not in created_ids)
            error_parts.append(f"write_or_verify_error: {exc}")
        finally:
            cleanup_executed = True
            try:
                scoped_ids = validate_canary_cleanup_targets(created_ids, created_ids)
                if scoped_ids:
                    await _maybe_await(cleanup_action(scoped_ids))
                    cleaned_ids = list(scoped_ids)
                cleanup_succeeded = True
            except Exception as cleanup_exc:
                cleanup_succeeded = False
                error_parts.append(f"cleanup_error: {cleanup_exc}")

        after: CanarySnapshot = await _maybe_await(read_probe())

        remaining_created = sorted(set(created_ids) & set(after.canary_ids))
        canary_residue = max(0, after.canary_account_count)
        baseline_non_canary = set(baseline.non_canary_ids)
        after_non_canary = set(after.non_canary_ids)
        non_canary_intact = baseline_non_canary.issubset(after_non_canary) and (
            (after.total_count - after.canary_account_count) >= (baseline.total_count - baseline.canary_account_count)
        )

        blocking_reasons: list[str] = []
        if canary_residue != 0:
            blocking_reasons.append(f"RESIDUE_DETECTED: canary_account_residue={canary_residue} (expected 0)")
        if remaining_created:
            blocking_reasons.append(f"RESIDUE_DETECTED: created_ids still present: {remaining_created}")
        if not non_canary_intact:
            blocking_reasons.append("RESIDUE_DETECTED: non-QA baseline records were modified or reduced")
        if not cleanup_succeeded:
            blocking_reasons.append("CLEANUP_FAILED: mandatory teardown raised an error")

        zero_residue = not blocking_reasons
        if not zero_residue:
            status: CanaryStatus = "RESIDUE_DETECTED"
            release_blocked = True
        elif write_outcome == "PASS":
            status = "CLEAN_PASS"
            release_blocked = False
        else:
            status = "CLEAN_AFTER_FAILURE"
            release_blocked = True

        return self._seal(
            CanaryReconciliationReport(
                run_id=run_id,
                pack_slug=pack.slug,
                environment=environment,
                actor_id=actor_id,
                canary_tag=guard.canary_tag,
                status=status,
                write_outcome=write_outcome,
                cleanup_executed=cleanup_executed,
                cleanup_succeeded=cleanup_succeeded,
                zero_residue_verified=zero_residue,
                release_blocked=release_blocked,
                created_ids=created_ids,
                cleaned_ids=cleaned_ids,
                remaining_created_ids=remaining_created,
                canary_account_residue=canary_residue,
                non_canary_baseline_intact=non_canary_intact,
                baseline_snapshot=baseline,
                after_snapshot=after,
                error_detail="; ".join(error_parts),
                blocking_reasons=blocking_reasons,
            )
        )

    @staticmethod
    def _seal(report: CanaryReconciliationReport) -> CanaryReconciliationReport:
        proof = stable_digest(report.model_dump(mode="json", exclude={"reconciliation_proof"}))
        return report.model_copy(update={"reconciliation_proof": proof})
