"""AI DOM/A11y-Driven Locator Self-Heal: auto-propose replacement selector, patch YAML, verify & adopt."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.qa_agent.pack_loader import dump_suite_yaml
from app.qa_agent.schema import SuiteSpec
from app.services import ai_client

_SELF_HEAL_PROMPT = """你是一名资深自动化测试工程师。某条 UI 自动化步骤因定位器（selector）失效而失败。
请基于提供的【原失效选择器】、【步骤标题】以及【失败时刻页面真实采集的 interactive_dom_snapshot】，
从真实存在的 DOM 元素中挑选最稳健的替代选择器（优先 [data-testid=...] > #id > [aria-label=...] > 语义 CSS）。

严格只输出一个 JSON 对象：
{
  "new_selector": "<必须来自真实 DOM 快照中的稳定 CSS 选择器>",
  "confidence": 0.92,
  "rationale": "<简短中文说明为何该元素与原定位器语义一致>"
}
"""


def _extract_old_selector(suite: SuiteSpec, case_id: str) -> str:
    for step in suite.steps:
        if step.id != case_id:
            continue
        for a in step.assertions:
            if a.kind in {"selector_visible", "no_element_occlusion"} and a.path:
                return a.path
        if step.wait_selector:
            return step.wait_selector
        for act in step.actions:
            if act.get("selector"):
                return str(act["selector"])
    return ""


def _load_dom_snapshot_from_artifacts(artifacts: list[dict[str, Any]], case_id: str) -> list[dict[str, Any]]:
    for art in artifacts:
        if art.get("step_id") == case_id and art.get("kind") == "browser_observation":
            p = Path(str(art.get("path") or ""))
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    snap = data.get("interactive_dom_snapshot")
                    if isinstance(snap, list):
                        return snap[:40]
                except (OSError, ValueError, AttributeError):
                    # A damaged observation does not invalidate the next candidate.
                    continue
    return []


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9\u4e00-\u9fff]+", (text or "").lower()) if len(t) >= 2}


def _heuristic_match_selector(
    old_selector: str, step_title: str, dom_snapshot: list[dict[str, Any]]
) -> tuple[str, float, str]:
    target_toks = _tokens(old_selector) | _tokens(step_title)
    best_sel = ""
    best_score = -1.0
    best_el: dict[str, Any] = {}
    for el in dom_snapshot:
        hint = str(el.get("css_hint") or "").strip()
        if not hint:
            continue
        cand_toks = _tokens(
            " ".join(
                str(el.get(k) or "")
                for k in ("data_testid", "id", "aria_label", "name", "placeholder", "text", "role", "css_hint")
            )
        )
        overlap = len(target_toks & cand_toks)
        bonus = 0.5 if el.get("data_testid") else (0.3 if el.get("id") else 0.0)
        score = overlap + bonus
        if score > best_score:
            best_score = score
            best_sel = hint
            best_el = el
    if not best_sel:
        raise ValueError("失败步骤的浏览器快照中未找到可用 DOM 候选元素，请先重新执行浏览器步骤或手动填写新选择器")
    conf = min(0.95, round(0.55 + 0.1 * min(4.0, best_score), 2))
    reason = f"基于失败页实时 DOM 语义匹配（tag={best_el.get('tag')}, text={best_el.get('text', '')!r}, hint={best_sel}）"
    return best_sel, conf, reason


def propose_self_heal_selector(
    db: Session | None,
    project_id: int,
    *,
    suite: SuiteSpec,
    run_cases: list[dict[str, Any]],
    run_artifacts: list[dict[str, Any]],
    case_id: str,
    old_selector: str = "",
) -> dict[str, Any]:
    """Automatically read latest failed DOM snapshot and propose a replacement selector via AI + heuristic fallback."""
    step = next((s for s in suite.steps if s.id == case_id), None)
    if step is None:
        raise ValueError(f"套件中不存在步骤 {case_id}")
    resolved_old = (old_selector or _extract_old_selector(suite, case_id)).strip()
    dom_snapshot = _load_dom_snapshot_from_artifacts(run_artifacts, case_id)

    # Also allow inline snapshot in case detail for lightweight/unit flows
    if not dom_snapshot:
        c_row = next((c for c in run_cases if c.get("case_id") == case_id), None)
        if c_row and isinstance((c_row.get("detail") or {}).get("interactive_dom_snapshot"), list):
            dom_snapshot = c_row["detail"]["interactive_dom_snapshot"][:40]

    if not dom_snapshot:
        raise ValueError(f"步骤 {case_id} 缺少浏览器实时 DOM 快照（interactive_dom_snapshot），请先执行一次真实浏览器步骤")

    ai_used = False
    new_sel = ""
    confidence = 0.0
    rationale = ""
    if db is not None:
        try:
            payload = {
                "case_id": case_id,
                "step_title": step.title,
                "old_selector": resolved_old,
                "interactive_dom_snapshot": dom_snapshot,
            }
            resp = ai_client.chat_completions_full(
                db,
                project_id,
                system_prompt=_SELF_HEAL_PROMPT,
                user_message=json.dumps(payload, ensure_ascii=False)[:18000],
                max_tokens=2048,
                temperature=0.1,
                json_mode=True,
            )
            parsed = ai_client.parse_json_object(resp["content"])
            cand = str(parsed.get("new_selector") or "").strip()
            if cand:
                score = float(parsed.get("confidence", 0.85))
                if not 0 <= score <= 1:
                    raise ValueError("Invalid selector confidence")
                rationale = str(parsed.get("rationale") or "AI 基于最新 DOM/A11y 树推荐")
                new_sel = cand
                confidence = score
                ai_used = True
        except Exception:
            # Discard the entire suggestion if only part of the reply parsed.
            new_sel = ""

    if not new_sel:
        new_sel, confidence, rationale = _heuristic_match_selector(resolved_old, step.title, dom_snapshot)

    _, _, diff_preview = patch_suite_locator(suite, case_id=case_id, old_selector=resolved_old, new_selector=new_sel)
    return {
        "case_id": case_id,
        "old_selector": resolved_old,
        "new_selector": new_sel,
        "confidence": confidence,
        "rationale": rationale,
        "ai_used": ai_used,
        "dom_candidates_count": len(dom_snapshot),
        "diff_preview": diff_preview,
    }


def patch_suite_locator(
    suite: SuiteSpec,
    *,
    case_id: str,
    old_selector: str,
    new_selector: str,
) -> tuple[SuiteSpec, str, dict[str, Any]]:
    """Return a non-destructive patched SuiteSpec + YAML + structured diff summary."""
    new_sel = (new_selector or "").strip()
    if not new_sel:
        raise ValueError("new_selector 不能为空")

    data = copy.deepcopy(suite.model_dump(mode="python"))
    patched = False
    changes: list[str] = []

    for step in data.get("steps") or []:
        if step.get("id") != case_id:
            continue
        if step.get("wait_selector") and (not old_selector or step["wait_selector"] == old_selector):
            changes.append(f"wait_selector: {step['wait_selector']!r} -> {new_sel!r}")
            step["wait_selector"] = new_sel
            patched = True
        for assertion in step.get("assertions") or []:
            if assertion.get("kind") in {"selector_visible", "no_element_occlusion"}:
                if not old_selector or assertion.get("path") == old_selector:
                    changes.append(f"assertion[{assertion['kind']}].path: {assertion.get('path')!r} -> {new_sel!r}")
                    assertion["path"] = new_sel
                    patched = True
        for action in step.get("actions") or []:
            if action.get("selector") and (not old_selector or action["selector"] == old_selector):
                changes.append(f"action[{action.get('type')}].selector: {action['selector']!r} -> {new_sel!r}")
                action["selector"] = new_sel
                patched = True

    if not patched:
        raise ValueError(f"在步骤 {case_id} 中未匹配到可修复的选择器（old_selector={old_selector!r}）")

    updated = SuiteSpec.model_validate(data)
    yaml_text = dump_suite_yaml(updated)
    return updated, yaml_text, {"case_id": case_id, "old_selector": old_selector, "new_selector": new_sel, "changes": changes}
