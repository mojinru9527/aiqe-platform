"""Dual-Layer Evaluation Scoring Engine.

Layer 1 (`score_eval_set_quality`):
  Scores the Evaluation Set itself (0-100 across 5 objective dimensions) BEFORE
  human sign-off and execution, preventing hallucinated APIs, vague oracles,
  and missing requirement/blast-radius coverage.

Layer 2 (`score_release_readiness`):
  Scores the tested release AFTER execution (4-state verdict:
  GO / CONDITIONAL_GO / BLOCKED / NO_GO + 4-dimension weighted score),
  honoring active TTL-bounded Risk Waivers (`WAIVED_FAIL`) while auto-expiring
  stale waivers and enforcing non-waivable P0 hard gates.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

ALL_7_DIMENSIONS: tuple[str, ...] = (
    "contract",
    "state_machine",
    "boundary_negative",
    "compatibility_blast",
    "security_invariant",
    "resilience_concurrency",
    "client_ux",
)

DIMENSION_LABELS: dict[str, str] = {
    "contract": "需求契约与端到端闭环",
    "state_machine": "状态机与生命周期全路径",
    "boundary_negative": "边界值、等价类与逆向拒绝",
    "compatibility_blast": "存量兼容与上下游爆炸半径",
    "security_invariant": "业务不变量与安全/权限红线",
    "resilience_concurrency": "现实异常与并发韧性",
    "client_ux": "真实客户端表现与本地化体验",
}

SCOPE_PROFILE_DIMENSIONS: dict[str, tuple[str, ...]] = {
    "lite": ("contract", "compatibility_blast", "client_ux"),
    "standard": (
        "contract",
        "state_machine",
        "boundary_negative",
        "compatibility_blast",
        "security_invariant",
        "client_ux",
    ),
    "full": ALL_7_DIMENSIONS,
}

VAGUE_ORACLE_PHRASES: tuple[str, ...] = (
    "显示正常",
    "交互流畅",
    "符合预期",
    "体验良好",
    "无明显问题",
    "looks good",
    "works fine",
)

PRIORITY_WEIGHTS: dict[str, float] = {"P0": 3.0, "P1": 2.0, "P2": 1.0}


def _loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not raw:
        return default
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _is_oracle_clear(oracle: dict[str, Any]) -> bool:
    if not isinstance(oracle, dict) or not oracle:
        return False
    checks = oracle.get("checks") or oracle.get("assertions") or []
    summary = str(oracle.get("expected") or oracle.get("summary") or "").strip()
    if checks and isinstance(checks, list) and len(checks) > 0:
        return True
    if not summary or len(summary) < 6:
        return False
    low = summary.lower()
    if any(phrase in low for phrase in VAGUE_ORACLE_PHRASES) and not any(
        tok in low for tok in ("200", "401", "403", "404", "0px", "overflow", "http", "字段", "状态", "返回", "跳转", "回读")
    ):
        return False
    return True


def score_eval_set_quality(
    items: list[dict[str, Any]],
    *,
    ac_ids: list[str],
    scope_profile: str = "standard",
    api_catalog_paths: set[str] | None = None,
    expected_impact_modules: list[str] | None = None,
) -> dict[str, Any]:
    """Layer 1: Score an EvalSet (0-100) across 5 objective QA dimensions before execution."""
    active_items = [it for it in items if str(it.get("review_action") or "keep") != "deleted"]
    deductions: list[str] = []

    # 1. Requirement AC coverage (25 pts)
    covered_acs: set[str] = set()
    has_negative_or_boundary = any(it.get("dimension") == "boundary_negative" for it in active_items)
    for it in active_items:
        trace = _loads(it.get("source_trace_json") or it.get("source_trace"), {})
        ac_ref = trace.get("ac_ref")
        if isinstance(ac_ref, str) and ac_ref:
            covered_acs.add(ac_ref)
        elif isinstance(ac_ref, list):
            covered_acs.update(str(a) for a in ac_ref if a)
    if ac_ids:
        missing_acs = [a for a in ac_ids if a not in covered_acs]
        req_score = 25.0 * (len(ac_ids) - len(missing_acs)) / len(ac_ids)
        if missing_acs:
            deductions.append(f"未覆盖需求验收点: {', '.join(missing_acs[:5])}")
        if scope_profile != "lite" and not has_negative_or_boundary:
            req_score = max(0.0, req_score - 4.0)
            deductions.append("缺少边界值/逆向拒绝类评测项")
    else:
        missing_acs = []
        req_score = 25.0 if any(it.get("dimension") == "contract" for it in active_items) else 10.0

    # 2. History risk & blast radius coverage (20 pts)
    blast_items = [it for it in active_items if it.get("dimension") == "compatibility_blast"]
    kb_traced = [
        it
        for it in active_items
        if (
            (_loads(it.get("source_trace_json") or it.get("source_trace"), {}).get("kb_source_ids"))
            or (_loads(it.get("source_trace_json") or it.get("source_trace"), {}).get("xmind_ref"))
            or (_loads(it.get("source_trace_json") or it.get("source_trace"), {}).get("defect_ref"))
        )
    ]
    hist_score = 0.0
    if blast_items:
        hist_score += 12.0
    else:
        deductions.append("缺少存量兼容/爆炸半径回归评测项")
    if kb_traced or not expected_impact_modules:
        hist_score += 8.0
    else:
        deductions.append("评测项未关联知识库历史规则/XMind/缺陷溯源")

    # 3. Executability & anti-hallucination (20 pts)
    hallucinated_paths: list[str] = []
    exec_score = 20.0
    known_paths = api_catalog_paths or set()
    for it in active_items:
        spec = _loads(it.get("executable_spec_json") or it.get("executable_spec"), {})
        api_path = str(spec.get("api_path") or "").strip()
        if api_path and known_paths and api_path not in known_paths:
            hallucinated_paths.append(f"{it.get('item_code', '')}:{api_path}")
        if spec.get("risk_level") == "L1" and not spec.get("teardown_path"):
            exec_score -= 5.0
            deductions.append(f"{it.get('item_code', '')} 为 L1 写操作但缺少 teardown 回滚路径")
    if hallucinated_paths:
        exec_score = max(0.0, exec_score - 10.0 * len(hallucinated_paths))
        deductions.append(f"疑似编造不存在的 API 路径: {', '.join(hallucinated_paths[:3])}")
    if not active_items:
        exec_score = 0.0

    # 4. Oracle clarity (20 pts)
    vague_codes: list[str] = []
    clear_count = 0
    for it in active_items:
        oracle = _loads(it.get("oracle_json") or it.get("oracle"), {})
        if _is_oracle_clear(oracle):
            clear_count += 1
        else:
            vague_codes.append(str(it.get("item_code") or it.get("title") or "item"))
    oracle_score = (20.0 * clear_count / len(active_items)) if active_items else 0.0
    if vague_codes:
        deductions.append(f"存在模糊预期 Oracle（需细化为可机判条件）: {', '.join(vague_codes[:5])}")

    # 5. Multi-client & security coverage (15 pts)
    all_clients: set[str] = set()
    for it in active_items:
        cls = _loads(it.get("target_clients_json") or it.get("target_clients"), [])
        if isinstance(cls, list):
            all_clients.update(str(c) for c in cls)
    has_mobile = any(c != "desktop_chromium" and c != "api" for c in all_clients)
    has_security = any(it.get("dimension") == "security_invariant" for it in active_items)
    multi_sec_score = 0.0
    if has_mobile:
        multi_sec_score += 8.0
    else:
        deductions.append("未覆盖移动真机客户端（Android Chrome / iPhone Safari）")
    if has_security or scope_profile == "lite":
        multi_sec_score += 7.0
    else:
        deductions.append("缺少业务不变量/安全权限红线评测项")

    total = round(min(100.0, max(0.0, req_score + hist_score + exec_score + oracle_score + multi_sec_score)), 1)
    from app.services.eval.evidence import supported_checks
    from app.services.eval.rules import RULES

    unsupported = []
    for it in active_items:
        mode = it.get("execution_mode")
        if not mode or mode == "manual_only":
            continue
        checks = _loads(it.get("oracle_json") or it.get("oracle"), {}).get("checks") or []
        if mode == "site_evidence":
            valid = checks == ["site_isolation", "locale_consistency", "sport_isolation"]
        elif mode == "care_evidence":
            from app.services.eval.care import PROTOCOL
            spec = _loads(it.get("executable_spec_json") or it.get("executable_spec"), {})
            valid = spec.get("care") in {"visitor","desktop","archive","journey","policy","review","entry","host","member","dependency",*PROTOCOL} and checks == ["care_"+spec["care"]]
        elif mode == "news_evidence":
            spec = _loads(it.get("executable_spec_json") or it.get("executable_spec"), {})
            valid = spec.get("stage") in {"initial","switched","returned","titles"} and checks and all(
                isinstance(name,str) and name in RULES for name in checks)
        else:
            valid = supported_checks(checks)
        if not valid:
            unsupported.append(it.get("item_code"))
    if unsupported:
        deductions.append("自动检查未绑定采集能力，请补充或转人工核验")
        total = min(total, 79.0)
    # Only dimensions applicable to a bounded, fully executable scenario are scored.
    if (active_items and not missing_acs and not unsupported and not vague_codes
            and all(i.get("execution_mode") in {"news_evidence","care_evidence"} for i in active_items)):
        deductions = [s for s in deductions if not s.startswith("缺少")]
        total = round(100 * (req_score + exec_score + oracle_score + hist_score + multi_sec_score) /
                      (100 - (12 if not blast_items else 0) - (7 if not has_security and scope_profile!="lite" else 0)
                       - (8 if not has_mobile else 0)), 1)
        total = min(100.0, total)
    manual = [it for it in active_items if it.get("execution_mode") == "manual_only"]
    from app.services.eval.care import UNSUPPORTED

    specs = [_loads(i.get("executable_spec_json") or i.get("executable_spec"), {}) for i in active_items]
    dependencies = sum(spec.get("care") in {"dependency","policy","review"} for spec in specs)
    unavailable = sum(bool(spec.get("care")) and spec.get("case") in UNSUPPORTED for spec in specs)
    planned = len(active_items)
    if manual:
        deductions.append(f"{len(manual)} 项需人工取证，未计为自动覆盖")
        total = min(total, 85.0)
    return {
        "unsupported": unsupported,
        "automatic_coverage": round(
            100 * (planned - len(manual) - len(unsupported) - dependencies - unavailable) / planned, 1
        ) if planned else 0,
        "manual_count": len(manual),
        "blocked_dependencies": dependencies,
        "requirement_coverage": round(100*(len(ac_ids)-len(missing_acs))/len(ac_ids),1) if ac_ids else None,
        "total_score": total,
        "passed_threshold": total >= 80.0,
        "threshold": 80.0,
        "active_item_count": len(active_items),
        "dimensions": {
            "requirement_coverage": {"score": round(req_score, 1), "max": 25.0},
            "history_risk_coverage": {"score": round(hist_score, 1), "max": 20.0},
            "executability_anti_hallucination": {"score": round(exec_score, 1), "max": 20.0},
            "oracle_clarity": {"score": round(oracle_score, 1), "max": 20.0},
            "multi_client_security": {"score": round(multi_sec_score, 1), "max": 15.0},
        },
        "deductions": deductions,
        "missing_ac_ids": missing_acs,
        "hallucinated_paths": hallucinated_paths,
        "vague_item_codes": vague_codes,
    }


def score_release_readiness(
    items: list[dict[str, Any]],
    waivers: list[dict[str, Any]] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Layer 2: Compute 4-state release verdict (GO/CONDITIONAL_GO/BLOCKED/NO_GO) + weighted score."""
    current_time = now or datetime.now(UTC)
    active_items = [it for it in items if str(it.get("review_action") or "keep") != "deleted"]

    active_waiver_by_item: dict[int, dict[str, Any]] = {}
    expired_waiver_ids: list[int] = []
    for w in waivers or []:
        if w.get("status") != "active":
            continue
        exp = w.get("expires_at")
        if isinstance(exp, str) and exp:
            try:
                exp = datetime.fromisoformat(exp.replace("Z", "+00:00"))
            except Exception:
                exp = None
        if isinstance(exp, datetime) and not exp.tzinfo:
            exp = exp.replace(tzinfo=UTC)
        if w.get("waiver_type") != "risk_waive" or not isinstance(exp, datetime) or exp <= current_time:
            if w.get("id") is not None:
                expired_waiver_ids.append(int(w["id"]))
            continue
        if w.get("eval_item_id") is not None:
            active_waiver_by_item[int(w["eval_item_id"])] = w

    counts = {"PASS": 0, "FAIL": 0, "WAIVED_FAIL": 0, "BLOCKED": 0, "NOT_RUN": 0}
    hard_gate_failures: list[str] = []
    unwaived_failures: list[str] = []
    waived_codes: list[str] = []
    blocked_codes: list[str] = []

    weighted_pass = 0.0
    weighted_total = 0.0
    ux_pass = 0
    ux_total = 0
    reg_pass = 0
    reg_total = 0
    gaps: dict[str, int] = {}
    p0_required = p0_verified = p0_failed = 0
    targets = measured = covered = 0
    human_measured = 0
    evidence_items = 0

    for it in active_items:
        item_id = int(it.get("id") or 0)
        code = str(it.get("item_code") or f"#{item_id}")
        prio = str(it.get("priority") or "P1")
        w_val = PRIORITY_WEIGHTS.get(prio, 1.0)
        raw_outcome = str(it.get("execution_outcome") or "NOT_RUN")
        is_hard = bool(it.get("is_hard_gate")) or prio == "P0"

        effective = raw_outcome if raw_outcome in counts else "BLOCKED"
        if raw_outcome in {"FAIL", "WAIVED_FAIL"}:
            has_valid_waiver = item_id in active_waiver_by_item
            if has_valid_waiver and not is_hard:
                effective = "WAIVED_FAIL"
                waived_codes.append(code)
            elif raw_outcome == "WAIVED_FAIL":
                effective = "FAIL"

        counts[effective] = counts.get(effective, 0) + 1

        summary = it.get("execution_summary") or {}
        manual = it.get("execution_mode") == "manual_only"
        required = it.get("target_clients") or ["desktop_chromium"]
        records = summary.get("records", [])
        if manual:
            targets += len(required)
            latest = {h.get("client"): h for h in summary.get("history", []) if h.get("client") in required}
            covered += len(latest)
            complete = sum(bool(h.get("note")) and h.get("outcome") in {"PASS","FAIL"} for h in latest.values())
            if effective == "BLOCKED" and complete == len(required):
                complete = 0
            measured += complete
            human_measured += complete
            evidence_items += int(complete == len(required))
        else:
            targets += len(required)
            complete = 0
            for client in required:
                matches = [r for r in records if r.get("client") == client]
                if len(matches)!=1:
                    continue
                row = matches[0]
                if row.get("gap"):
                    gaps[row["gap"]] = gaps.get(row["gap"], 0) + 1
                if row.get("run_id") or any(a.get("status") in ("PASS", "FAIL") for a in row.get("assertions", [])):
                    covered += 1
                if (row.get("outcome") in {"PASS","FAIL"} and (row.get("assertions") or row.get("run_id"))
                        and not any(a.get("status")=="BLOCKED" for a in row.get("assertions",[]))):
                    complete += 1
            measured += complete
            evidence_items += int(complete == len(required) and effective in {"PASS","FAIL","WAIVED_FAIL"})

        if prio == "P0":
            p0_required += len(required)
            p0_verified += complete
            p0_failed += int(effective == "FAIL")

        if effective in {"PASS", "FAIL", "WAIVED_FAIL"}:
            weighted_total += w_val
            if effective == "PASS":
                weighted_pass += w_val

        if effective == "FAIL":
            if is_hard:
                hard_gate_failures.append(f"{code} ({prio})")
            else:
                unwaived_failures.append(f"{code} ({prio})")
        elif effective == "BLOCKED":
            blocked_codes.append(code)

        dim = str(it.get("dimension") or "")
        if dim == "client_ux" and effective in {"PASS", "FAIL", "WAIVED_FAIL"}:
            ux_total += 1
            if effective == "PASS":
                ux_pass += 1
        if dim == "compatibility_blast" and effective in {"PASS", "FAIL", "WAIVED_FAIL"}:
            reg_total += 1
            if effective == "PASS":
                reg_pass += 1

    func_score = 40.0 * (weighted_pass / weighted_total) if weighted_total > 0 else 0.0
    ux_score = 25.0 * ux_pass / ux_total if ux_total else 0.0
    reg_score = 20.0 * reg_pass / reg_total if reg_total else 0.0
    evid_score = 15.0 * measured / targets if targets else 0.0
    release_score = round(min(100.0, func_score + ux_score + reg_score + evid_score), 1)

    if not active_items:
        verdict = "PENDING"
    elif hard_gate_failures or unwaived_failures:
        verdict = "NO_GO"
    elif blocked_codes:
        verdict = "BLOCKED"
    elif counts.get("NOT_RUN", 0):
        verdict = "PENDING"
    elif measured != targets or evidence_items != len(active_items):
        verdict = "BLOCKED"
    elif waived_codes:
        verdict = "CONDITIONAL_GO"
    else:
        verdict = "GO"

    return {
        "coverage": {
            "gaps": gaps,
            "p0": {"required": p0_required, "verified": p0_verified, "failed_items": p0_failed},
            "required":targets, "observed":covered, "verified":measured,
            "human_verified": human_measured, "automatic_verified": measured-human_measured,
            "target_percent":round(100*covered/targets,1) if targets else None,
            "evidence_percent":round(100*measured/targets,1) if targets else None,
            "tested_pass_percent":round(100*counts["PASS"]/sum(counts[k] for k in ("PASS","FAIL","WAIVED_FAIL")),1) if weighted_total else None,
            "unresolved":counts["FAIL"]+counts["BLOCKED"]+counts["NOT_RUN"]+counts["WAIVED_FAIL"],
        },
        "release_score": release_score,
        "release_verdict": verdict,
        "hard_gate_failures": hard_gate_failures,
        "unwaived_failures": unwaived_failures,
        "waived_items": waived_codes,
        "blocked_items": blocked_codes,
        "expired_waiver_ids": expired_waiver_ids,
        "counts": counts,
        "dimensions": {
            "functional_correctness": {"score": round(func_score, 1), "max": 40.0},
            "mobile_ux_compatibility": {"score": round(ux_score, 1) if ux_total else None, "max": 25.0},
            "regression_stability": {"score": round(reg_score, 1) if reg_total else None, "max": 20.0},
            "evidence_completeness": {"score": round(evid_score, 1), "max": 15.0},
        },
    }
