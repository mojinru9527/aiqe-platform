"""Audit scoped retries without granting a release from a union of unrelated runs."""

from collections import defaultdict, Counter

from app.services.eval.care_coverage import verify, RISKS


def ledger(batches):
    """Use the primary target matrix. Never backfill a phone from a desktop or drop a first failure.

    Batches are supplied in chronological order. This is a diagnostic view only.
    A later pass can resolve missing evidence but cannot erase a contradiction.
    """
    targets = {}
    receipts = defaultdict(list)
    for label, detail in batches:
        batch = detail.get("eval_set_hash")
        seen = set()
        for item in detail["items"]:
            key = item.get("source_trace", {}).get("care_id")
            if not key:
                continue
            if key in seen:
                raise ValueError("duplicate case " + key)
            seen.add(key)
            clients = item.get("target_clients", [])
            if not clients or len(clients) != len(set(clients)):
                raise ValueError("invalid targets " + key)
            targets.setdefault(key, tuple(clients))
            state, category = verify(item, batch)
            records = item.get("execution_summary", {}).get("records", [])
            for client in clients:
                found = [r for r in records if r.get("client") == client]
                row = found[0] if len(found) == 1 else {}
                # Quarantine the whole item when its receipt set cannot be verified.
                invalid = state == "BLOCKED" and category in {
                    "UNBOUND",
                    "MISSING_TARGET",
                    "RECEIPT_MISMATCH",
                    "INCOMPLETE",
                    "NO_COUNTEREXAMPLE",
                }
                gap = category if invalid else row.get("gap", "")
                status = "BLOCKED" if invalid else row.get("outcome", "BLOCKED")
                pending = [a["check"] for a in row.get("assertions", []) if a.get("status") == "BLOCKED"]
                failed = [a["check"] for a in row.get("assertions", []) if a.get("status") == "FAIL"]
                risk = RISKS.get(key)
                focus = next((a["status"] for a in row.get("assertions", []) if a["check"] == risk), None)
                receipts[key, client].append(
                    dict(
                        batch=label,
                        outcome=status,
                        gap=gap,
                        missing=pending,
                        failures=failed,
                        risk=focus if not invalid else None,
                    )
                )
    report = {}
    for key, clients in targets.items():
        channels = {}
        for client in clients:
            attempts = receipts[key, client]
            states = {a["outcome"] for a in attempts}
            best = next((s for s in ("FAIL", "PASS") if s in states), "BLOCKED")
            entry = next((a for a in reversed(attempts) if a["outcome"] == best), attempts[-1])
            channels[client] = dict(
                outcome=best,
                source=entry["batch"],
                gap=entry["gap"],
                conflict={"FAIL", "PASS"} <= states,
                attempts=attempts,
            )
        observed = {c["outcome"] for c in channels.values()}
        state = "FAIL" if "FAIL" in observed else "PASS" if observed == {"PASS"} else "BLOCKED"
        report[key] = dict(outcome=state, clients=channels)
    return dict(cases=report, summary=dict(Counter(r["outcome"] for r in report.values())))
