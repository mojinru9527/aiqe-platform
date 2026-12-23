"""Generic Multi-Actor Concurrency & Account Isolation Primitives (100% project-agnostic)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from app.qa_agent.pack_loader import stable_digest


async def run_concurrent_race(
    *,
    binding: dict[str, Any],
    prepare: Callable[[list[str]], Awaitable[None]],
    fire_a: Callable[[str], Awaitable[Any]],
    fire_b: Callable[[str], Awaitable[Any]],
    observe: Callable[[list[str]], Awaitable[dict[str, list[int]]]],
    tag_prefix: str,
    trials: int = 3,
) -> dict[str, Any]:
    """Execute staggered multi-actor race trials and seal observations with SHA256 binding.

    Trial schedules cycle through:
      0: simultaneous (A + B concurrently)
      1: A before B
      2: B before A
    """
    if trials < 1:
        raise ValueError("trials must be >= 1")
    results: list[dict[str, Any]] = []
    all_consistent = True
    for idx in range(trials):
        marks = [f"{tag_prefix}-t{idx}-A", f"{tag_prefix}-t{idx}-B"]
        await prepare(marks)
        mode = idx % 3
        if mode == 0:
            await asyncio.gather(fire_a(marks[0]), fire_b(marks[1]))
        elif mode == 1:
            await fire_a(marks[0])
            await fire_b(marks[1])
        else:
            await fire_b(marks[1])
            await fire_a(marks[0])
        views = await observe(marks)
        if not isinstance(views, dict) or not views:
            all_consistent = False
            trial_ok = False
        else:
            canonical = next(iter(views.values()))
            valid_perm = sorted(canonical) == [0, 1] and len(canonical) == 2
            trial_ok = valid_perm and all(v == canonical for v in views.values())
            if not trial_ok:
                all_consistent = False
        results.append(
            {
                "trial": idx,
                "schedule": ("concurrent", "a_first", "b_first")[mode],
                "views": views,
                "ok": trial_ok,
            }
        )
    return {
        "binding": dict(binding),
        "trials": results,
        "trial_count": len(results),
        "all_consistent": all_consistent,
        "trial_digest": stable_digest([binding, results]),
    }


def verify_race_digest(report: dict[str, Any], *, expected_trials: int = 3) -> bool:
    """Fail-closed tamper verification for a multi-actor race report."""
    if not isinstance(report, dict):
        return False
    trials = report.get("trials")
    if not isinstance(trials, list) or len(trials) != expected_trials:
        return False
    expected = stable_digest([report.get("binding"), trials])
    return (
        report.get("trial_digest") == expected
        and report.get("all_consistent") is True
        and all(isinstance(t, dict) and t.get("ok") is True for t in trials)
    )


def verify_account_isolation(
    *,
    before_surface: dict[str, Any],
    after_surface: dict[str, Any],
    owner_avatars: list[str] | None = None,
    stale_surface: dict[str, Any] | None = None,
    unread_pair: list[int | None] | None = None,
) -> dict[str, Any]:
    """Audit cross-account body, draft, summary, unread, avatar, and stale-tab isolation."""
    old_body = int(before_surface.get("old_body", 0) or 0) + int(after_surface.get("old_body", 0) or 0)
    old_draft = int(before_surface.get("old_draft", 0) or 0) + int(after_surface.get("old_draft", 0) or 0)
    old_summary = int(before_surface.get("old_summary", 0) or 0) + int(after_surface.get("old_summary", 0) or 0)
    nonempty_unknown = after_surface.get("unknown_nonempty_draft") is True

    stale_leaked = 0
    if isinstance(stale_surface, dict):
        stale_leaked = (
            int(stale_surface.get("old_marker_leaked", 0) or 0)
            + int(stale_surface.get("late_reply_leaked", 0) or 0)
            + int(stale_surface.get("summary_or_draft_leaked", 0) or 0)
        )

    unread_verdict: bool | None = None
    if (
        isinstance(unread_pair, list)
        and len(unread_pair) == 2
        and all(type(v) is int and v >= 0 for v in unread_pair)
    ):
        unread_verdict = unread_pair[1] == unread_pair[0]

    b_avatars = list(before_surface.get("loaded_avatars") or [])
    a_avatars = list(after_surface.get("loaded_avatars") or [])
    avatar_verdict: bool | None = None
    if owner_avatars and b_avatars and a_avatars:
        avatar_verdict = b_avatars == a_avatars and set(owner_avatars) != set(b_avatars)

    direct_leak = old_body > 0 or old_draft > 0 or old_summary > 0 or stale_leaked > 0
    if direct_leak or unread_verdict is False or avatar_verdict is False:
        outcome = "FAIL"
    elif nonempty_unknown or unread_verdict is None:
        outcome = "BLOCKED"
    else:
        outcome = "PASS"

    return {
        "outcome": outcome,
        "direct_leak": direct_leak,
        "old_body_hits": old_body,
        "old_draft_hits": old_draft,
        "old_summary_hits": old_summary,
        "stale_tab_leak_hits": stale_leaked,
        "unknown_nonempty_draft_preserved": nonempty_unknown,
        "unread_unchanged": unread_verdict,
        "avatar_distinct_and_stable": avatar_verdict,
    }
