"""Compare frozen cases across independent batches. Never write verdicts back to an eval set."""

from __future__ import annotations

from collections import Counter
from app.services.eval.care_contract import complete
from app.services.eval.news_evidence import digest

RISKS = {
    "ACC-03": "超限明示",
    "VIS-04": "超限明示",
    "INB-02": "超限明示",
    "SET-07": "超限明示",
    "INB-03": "头像对应",
    "INB-04": "有效头像",
    "SEAT-14": "双头像",
    "ARC-03": "双作者可追溯",
    "NEXT-02": "访客可辨",
    "MC-29": "保留或明确放弃",
    "VIEW-04": "Español 320px 越界控件数",
}


# Historical defects are grouped by risk. The same case may exercise multiple defects.
TICKETS = {
    "D01": {"AUTH-09": "首帧"},
    "D02": {"DESK-05": "草稿还原", "MC-29": "保留或明确放弃"},
    "D03": {
        "ACC-03": "超限明示",
        "IM-04": "超限提示",
        "INB-02": "超限明示",
        "MSG-02": "静默截断",
        "SET-07": "超限明示",
        "TR-30": "超限未截断",
        "VIS-04": "超限明示",
    },
    "D04": {"HIST-04": "首条可见消息保持"},
    "D05": {"VIEW-04": "320px 越界控件数"},
    "D06": {"OPEN-07": "双击新增问题次数"},
    "D07": {"INB-03": "头像对应", "INB-04": "有效头像", "MC-06": "头像加载", "SEAT-14": "双头像"},
    "D09": {"HIST-07": "可感知新消息"},
    "D11": {"ARC-03": "双作者可追溯", "TR-23": "归档作者"},
    "D13": {"NEXT-02": "访客可辨", "TR-23": "访客交接提示"},
    "D14": {"TR-09": "语义复核"},
}


def ticket_evidence(detail):
    by_key = {}
    for item in detail["items"]:
        key = item.get("source_trace", {}).get("care_id")
        if not key:
            continue
        if key in by_key:
            raise ValueError("duplicate case " + key)
        by_key[key] = item
    evidence = []
    for ticket, cases in TICKETS.items():
        for key, focus in cases.items():
            if key not in by_key:
                continue
            item = by_key[key]
            status, gap = verify(item, detail.get("eval_set_hash"))
            for row in item.get("execution_summary", {}).get("records", []):
                checks = [a["status"] for a in row.get("assertions", []) if focus in a["check"]]
                valid = gap not in {"MISSING_TARGET", "INCOMPLETE", "RECEIPT_MISMATCH", "UNBOUND", "NO_COUNTEREXAMPLE"}
                result = "BLOCKED"
                if valid and checks:
                    if "FAIL" in checks and status == "FAIL":
                        result = "FAIL"
                    elif set(checks) == {"PASS"}:
                        result = "PASS"
                evidence.append(
                    dict(ticket=ticket, case=key, focus=focus, client=row["client"], condition=result, outcome=status)
                )
    return evidence


def verify(item, batch):
    """Recompute coverage from the per-client receipts, rejecting duplicate or substituted evidence."""
    spec = item["executable_spec"]
    key = spec["case"]
    summary = item.get("execution_summary") or {}
    records = summary.get("records", [])
    clients = item["target_clients"]
    if not batch or summary.get("verified_hash") != batch or key != item["source_trace"]["care_id"]:
        return "BLOCKED", "UNBOUND"
    if (
        not clients
        or len(set(clients)) != len(clients)
        or not records
        or Counter(r["client"] for r in records) != Counter(clients)
    ):
        return "BLOCKED", "MISSING_TARGET"
    gaps = set()
    outcomes = []
    for row in records:
        payload = {k: v for k, v in row.items() if k != "proof"}
        if row.get("proof") != digest([batch, item["item_code"], payload]):
            return "BLOCKED", "RECEIPT_MISMATCH"
        status = row["outcome"]
        if status in ("FAIL", "PASS") and key in {"TPL-01", "TPL-02", "TPL-03"}:
            flag = "template_menu_ready" if key == "TPL-03" else "template_distinct"
            if (row.get("device") or {}).get(flag) is not True:
                return "BLOCKED", "INCOMPLETE"
        if status == "PASS" and not complete(
            row, key, row["client"], spec["care"], batch, race_trials=spec.get("race_trials")
        ):
            return "BLOCKED", "INCOMPLETE"
        if status == "FAIL" and not any(a["status"] == "FAIL" for a in row.get("assertions", [])):
            return "BLOCKED", "NO_COUNTEREXAMPLE"
        if row.get("gap"):
            gaps.add(row["gap"])
        outcomes.append(status)
    result = "FAIL" if "FAIL" in outcomes else "PASS" if set(outcomes) == {"PASS"} else "BLOCKED"
    return result, ",".join(sorted(gaps))


def compare(detail, baseline):
    """baseline maps case IDs to independent PASS/FAIL references for the specified build."""
    batch = detail.get("eval_set_hash")
    items = {}
    for item in detail["items"]:
        key = item["source_trace"].get("care_id")
        if not key:
            continue
        if key in items:
            raise ValueError("duplicate case " + key)
        items[key] = item
    report = []
    for key, reference in baseline.items():
        if reference not in ("PASS", "FAIL"):
            raise ValueError("reference must be conclusive")
        item = items.get(key)
        outcome, gap = verify(item, batch) if item else ("BLOCKED", "NOT_SELECTED")
        difference = "NO_EVIDENCE" if outcome == "BLOCKED" else "AGREE" if outcome == reference else "RECHECK"
        report.append(
            dict(
                case=key,
                priority=item.get("priority") if item else None,
                reference=reference,
                observed=outcome,
                comparison=difference,
                risk=RISKS.get(key),
                gap=gap,
            )
        )
    return {"batch": batch, "summary": dict(Counter(x["comparison"] for x in report)), "cases": report}
