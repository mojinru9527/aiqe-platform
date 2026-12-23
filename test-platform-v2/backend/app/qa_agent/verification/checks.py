"""An observation is only positive evidence for its own target, role and client."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Callable, Mapping

from app.qa_agent.pack_loader import stable_digest


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class Unavailable(ValueError):
    """Safe-to-display explanation for a missing observation."""


@dataclass
class Checks:
    flow: str
    oracle: str
    run_id: str
    started_ms: int = field(default_factory=now_ms)
    items: list[dict[str, Any]] = field(default_factory=list)
    target: dict[str, Any] = field(default_factory=dict)

    def add(
        self,
        source: str,
        expected: str,
        actual: str,
        ok: bool | None,
        *,
        role: str = "",
        observed_ms: int | None = None,
        **scope: Any,
    ) -> None:
        status = "BLOCKED" if ok is None else ("PASS" if ok else "FAIL")
        self.items.append(
            {
                "kind": "business_observation",
                "path": source,
                "role": role,
                "scope": scope,
                "expected": expected,
                "actual": actual,
                "status": status,
                "error": "" if ok else f"{source} · {actual}",
                "oracle_ref": self.oracle,
                "oracle_layer": "REQ",
                "observed_ms": observed_ms or now_ms(),
            }
        )

    def result(self) -> dict[str, Any]:
        if not self.items:
            self.add("证据", "至少一项本轮观察", "没有可用观察", None)
        states = {item["status"] for item in self.items}
        outcome = "FAIL" if "FAIL" in states else ("BLOCKED" if "BLOCKED" in states else "PASS")
        for idx, item in enumerate(self.items, 1):
            item["ref"] = stable_digest([self.run_id, self.flow, self.target, idx, item])[:16]
        return {
            "outcome": outcome,
            "error_code": {"FAIL": "BUSINESS_MISMATCH", "BLOCKED": "EVIDENCE_INCOMPLETE", "PASS": ""}[outcome],
            "assertions": self.items,
            "reasons": [i["error"] for i in self.items if i["error"]],
            "detail": {
                "flow": self.flow,
                "target": self.target,
                "started_ms": self.started_ms,
                "finished_ms": now_ms(),
                "observed": sum(i["status"] != "BLOCKED" for i in self.items),
                "first_observation_ms": min(
                    (i["observed_ms"] - self.started_ms for i in self.items if i["status"] != "BLOCKED"),
                    default=None,
                ),
            },
        }


def collect_parallel(
    jobs: Mapping[str, Callable[[], dict[str, Any]]],
) -> dict[str, dict[str, Any] | Unavailable]:
    """Bounded independent reads. Preserve successes and never return raw exception text."""
    results: dict[str, dict[str, Any] | Unavailable] = {}
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(jobs)))) as workers:
        futures = {workers.submit(job): name for name, job in jobs.items()}
        for future in as_completed(futures):
            try:
                data = future.result()
                results[futures[future]] = data if isinstance(data, dict) else Unavailable("观察结构无效")
            except Unavailable as exc:
                results[futures[future]] = exc
            except Exception as exc:
                results[futures[future]] = Unavailable(f"观察失败或超时（{type(exc).__name__}）")
    return results
