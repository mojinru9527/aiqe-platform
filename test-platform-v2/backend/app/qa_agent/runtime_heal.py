"""Runtime Controlled Selector Self-Heal with Audit (100% project-agnostic).

Guarantees:
1. Checks Pack `ui_map` declared `fallback_selectors` first (`source="pack_fallback"`).
2. Falls back to live DOM semantic/structural scoring (`data-testid` > `#id` > `[aria-label]` > role/name > css_hint).
3. Fail-closed on low confidence (`< min_confidence`) and ambiguous ties (`top1 - top2 < ambiguity_margin`).
4. Every heal is stamped `heal_status="SELF_HEALED_PENDING_REVIEW"` and `review_required=True`;
   never silently pretends the original selector passed and never mutates files on disk.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.qa_agent.evidence_values import mapping_or_empty
from app.qa_agent.pack_loader import stable_digest

HealStatus = Literal["NOT_HEALED", "SELF_HEALED_PENDING_REVIEW"]
HealSource = Literal["pack_fallback", "dom_semantic_match"]

_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", re.IGNORECASE)
_UNSTABLE_ID_RE = re.compile(
    r"^(?::r[0-9a-z]+:|ember\d+|react-select-\d+.*|mui-\d+|ng-\d+|"
    r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}|"
    r".*[-_]\d{5,})$",
    re.IGNORECASE,
)
_TAG_PREFIX_RE = re.compile(r"^([a-z][a-z0-9-]*)(?=[.#\[:\s]|$)", re.IGNORECASE)
_ATTR_EQ_RE = re.compile(r"""\[([a-zA-Z0-9_-]+)\s*([*^$]?=)\s*["']?([^"'\]]+)["']?\]""")
_ID_SEL_RE = re.compile(r"#([A-Za-z_][A-Za-z0-9_-]*)")
_CLASS_SEL_RE = re.compile(r"\.([A-Za-z_][A-Za-z0-9_-]*)")

_IMPLICIT_TAG_ROLES: dict[str, str] = {
    "button": "button",
    "a": "link",
    "input": "textbox",
    "textarea": "textbox",
    "select": "combobox",
    "img": "img",
    "nav": "navigation",
    "main": "main",
    "article": "article",
    "form": "form",
}

_CSS_NOISE_TOKENS = frozenset(
    {
        "div",
        "span",
        "section",
        "class",
        "data",
        "testid",
        "aria",
        "label",
        "href",
        "src",
        "type",
        "role",
        "click",
        "tap",
        "open",
        "check",
        "verify",
        "assert",
        "audit",
        "inspect",
        "locate",
        "find",
        "read",
        "view",
        "input",
        "fill",
        "select",
        "button",
        "btn",
        "link",
        "icon",
        "item",
        "old",
        "new",
        "legacy",
        "stale",
        "点击",
        "打开",
        "校验",
        "检查",
        "输入",
        "选择",
        "按钮",
        "链接",
        "页面",
    }
)

_STEP_ROLE_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:button|btn)\b|按钮", re.IGNORECASE), "button"),
    (re.compile(r"\b(?:link|anchor)\b|链接", re.IGNORECASE), "link"),
    (re.compile(r"\b(?:input|textbox|field|searchbox)\b|输入框|输入", re.IGNORECASE), "textbox"),
)


def _extract_leaf_selector(selector: str) -> str:
    """Return the rightmost compound selector, ignoring spaces/combinators inside [...] or quotes."""
    sel = (selector or "").strip()
    if not sel:
        return ""
    bracket_depth = 0
    in_quote: str | None = None
    last_split = -1
    for idx, ch in enumerate(sel):
        if in_quote:
            if ch == in_quote and (idx == 0 or sel[idx - 1] != "\\"):
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif bracket_depth == 0 and ch in (" ", "\t", ">", "+", "~"):
            last_split = idx
    return sel[last_split + 1 :].strip()


class SelectorPatchProposal(BaseModel):
    """Auditable selector patch proposal awaiting human review (never auto-applied to disk)."""

    proposal_id: str
    page_ref: str = ""
    control_ref: str = ""
    step_title: str
    old_selector: str
    new_selector: str
    source: HealSource
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str
    heal_status: Literal["SELF_HEALED_PENDING_REVIEW"] = "SELF_HEALED_PENDING_REVIEW"
    review_required: bool = True
    auto_mutated_disk: bool = False
    candidate_summary: dict[str, Any] = Field(default_factory=dict)
    audit_proof: str = ""


class RuntimeHealResult(BaseModel):
    """Outcome of a single runtime self-heal attempt."""

    healed: bool
    heal_status: HealStatus
    review_required: bool
    selected_selector: str
    proposal: SelectorPatchProposal | None = None
    rejected_reason: str = ""
    evaluated_candidates: int = 0


def _tokenize(text: str) -> set[str]:
    if not text:
        return set()
    expanded = _CAMEL_SPLIT_RE.sub(" ", text)
    raw = set(_TOKEN_RE.findall(expanded.lower()))
    tokens = set(raw)
    for tok in raw:
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", tok):
            for idx in range(len(tok) - 1):
                tokens.add(tok[idx : idx + 2])
    return tokens


def _normalize_element(elem: dict[str, Any]) -> dict[str, Any]:
    attrs = mapping_or_empty(elem.get("attrs"))
    raw_classes = elem.get("classes")
    if isinstance(raw_classes, str):
        classes = [c.strip() for c in raw_classes.split() if c.strip()]
    elif isinstance(raw_classes, list):
        classes = [str(c).strip() for c in raw_classes if str(c).strip()]
    else:
        cls_attr = str(attrs.get("class") or "")
        classes = [c.strip() for c in cls_attr.split() if c.strip()]

    tag = str(elem.get("tag") or "").strip().lower()
    role = str(elem.get("role") or attrs.get("role") or "").strip().lower()
    if not role and tag in _IMPLICIT_TAG_ROLES:
        role = _IMPLICIT_TAG_ROLES[tag]

    data_testid = str(
        elem.get("data_testid")
        or elem.get("data-testid")
        or attrs.get("data-testid")
        or attrs.get("data-test-id")
        or ""
    ).strip()
    dom_id = str(elem.get("id") or attrs.get("id") or "").strip()
    aria_label = str(elem.get("aria_label") or elem.get("aria-label") or attrs.get("aria-label") or "").strip()
    name = str(elem.get("name") or attrs.get("name") or "").strip()
    text = str(elem.get("text") or elem.get("inner_text") or "").strip()
    placeholder = str(elem.get("placeholder") or attrs.get("placeholder") or "").strip()
    href = str(elem.get("href") or attrs.get("href") or "").strip()
    selector = str(elem.get("selector") or "").strip()
    css_hint = str(elem.get("css_hint") or "").strip()
    matched_selectors = [str(s).strip() for s in (elem.get("matched_selectors") or []) if str(s).strip()]

    return {
        "tag": tag,
        "role": role,
        "data_testid": data_testid,
        "id": dom_id,
        "aria_label": aria_label,
        "name": name,
        "text": text,
        "placeholder": placeholder,
        "href": href,
        "classes": classes,
        "selector": selector,
        "css_hint": css_hint,
        "matched_selectors": matched_selectors,
        "visible": elem.get("visible", True) is not False,
        "disabled": bool(elem.get("disabled", False)),
    }


def _escape_attr(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _is_stable_id(dom_id: str) -> bool:
    if not dom_id or len(dom_id) > 80:
        return False
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_:-]*", dom_id):
        return False
    return not bool(_UNSTABLE_ID_RE.match(dom_id))


def _synthesize_selector(norm: dict[str, Any]) -> tuple[str, float, str]:
    """Synthesize the highest-stability CSS selector for a DOM element.

    Returns (selector, stability_score, tier_name).
    Priority: data-testid > stable #id > [aria-label] > [role]/[name] > css_hint/selector > tag.class
    """
    if norm["data_testid"]:
        return f'[data-testid="{_escape_attr(norm["data_testid"])}"]', 0.30, "data-testid"
    if _is_stable_id(norm["id"]):
        return f'#{norm["id"]}', 0.26, "id"
    if norm["aria_label"]:
        return f'[aria-label="{_escape_attr(norm["aria_label"])}"]', 0.22, "aria-label"
    if norm["name"] and norm["tag"]:
        return f'{norm["tag"]}[name="{_escape_attr(norm["name"])}"]', 0.20, "tag-name"
    if norm["role"] and norm["name"]:
        return f'[role="{_escape_attr(norm["role"])}"][name="{_escape_attr(norm["name"])}"]', 0.19, "role-name"
    if norm["selector"]:
        return norm["selector"], 0.18, "selector"
    if norm["css_hint"]:
        return norm["css_hint"], 0.18, "css-hint"
    stable_classes = [c for c in norm["classes"] if len(c) >= 3 and not re.search(r"_[a-f0-9]{5,}$", c)]
    if norm["tag"] and stable_classes:
        return f'{norm["tag"]}.{stable_classes[0]}', 0.18, "tag-class"
    if norm["role"]:
        return f'[role="{_escape_attr(norm["role"])}"]', 0.12, "role"
    return "", 0.0, "none"


def _selector_matches_element(selector: str, norm: dict[str, Any]) -> bool:
    """Check whether a CSS selector matches a normalized live DOM snapshot node."""
    sel = (selector or "").strip()
    if not sel or not norm["visible"]:
        return False
    if sel == norm["selector"] or sel == norm["css_hint"] or sel in norm["matched_selectors"]:
        return True

    # Support comma-separated selector lists (match if any branch matches)
    if "," in sel:
        return any(_selector_matches_element(part.strip(), norm) for part in sel.split(",") if part.strip())

    # Evaluate the leaf compound selector if descendant combinator is present (bracket/quote aware)
    leaf = _extract_leaf_selector(sel)
    if not leaf:
        return False

    checked_any = False

    tag_m = _TAG_PREFIX_RE.match(leaf)
    if tag_m:
        checked_any = True
        if norm["tag"] != tag_m.group(1).lower():
            return False

    for id_val in _ID_SEL_RE.findall(leaf):
        checked_any = True
        if norm["id"] != id_val:
            return False

    for cls_val in _CLASS_SEL_RE.findall(leaf):
        checked_any = True
        if cls_val not in norm["classes"]:
            return False

    attr_lookup = {
        "data-testid": norm["data_testid"],
        "data-test-id": norm["data_testid"],
        "aria-label": norm["aria_label"],
        "role": norm["role"],
        "name": norm["name"],
        "id": norm["id"],
        "href": norm["href"],
        "placeholder": norm["placeholder"],
    }
    for attr_name, op, expected in _ATTR_EQ_RE.findall(leaf):
        checked_any = True
        actual = attr_lookup.get(attr_name.lower(), "")
        if not actual:
            return False
        if op == "=" and actual != expected:
            return False
        if op == "*=" and expected not in actual:
            return False
        if op == "^=" and not actual.startswith(expected):
            return False
        if op == "$=" and not actual.endswith(expected):
            return False

    return checked_any


def _extract_old_selector_tag(old_selector: str) -> str:
    leaf = _extract_leaf_selector(old_selector)
    m = _TAG_PREFIX_RE.match(leaf)
    return m.group(1).lower() if m else ""


def _infer_role_from_title(step_title: str) -> str:
    for pat, role in _STEP_ROLE_HINTS:
        if pat.search(step_title or ""):
            return role
    return ""


def _build_proposal(
    *,
    old_selector: str,
    new_selector: str,
    step_title: str,
    source: HealSource,
    confidence: float,
    reason: str,
    page_ref: str,
    control_ref: str,
    candidate_summary: dict[str, Any],
) -> SelectorPatchProposal:
    canonical = {
        "page_ref": page_ref,
        "control_ref": control_ref,
        "step_title": step_title,
        "old_selector": old_selector,
        "new_selector": new_selector,
        "source": source,
        "confidence": round(confidence, 4),
    }
    proof = stable_digest(canonical)
    return SelectorPatchProposal(
        proposal_id=f"heal-{proof[:12]}",
        page_ref=page_ref,
        control_ref=control_ref,
        step_title=step_title,
        old_selector=old_selector,
        new_selector=new_selector,
        source=source,
        confidence=round(confidence, 4),
        reason=reason,
        heal_status="SELF_HEALED_PENDING_REVIEW",
        review_required=True,
        auto_mutated_disk=False,
        candidate_summary=candidate_summary,
        audit_proof=proof,
    )


def attempt_runtime_self_heal(
    old_selector: str,
    step_title: str,
    dom_snapshot: Sequence[dict[str, Any]],
    *,
    fallback_selectors: Sequence[str] = (),
    expected_role: str = "",
    expected_label_pattern: str = "",
    page_ref: str = "",
    control_ref: str = "",
    min_confidence: float = 0.75,
    ambiguity_margin: float = 0.05,
    allow_multi_match: bool = False,
) -> RuntimeHealResult:
    """Attempt controlled runtime selector healing against a live DOM snapshot.

    Order:
      1. Pack `ui_map` declared `fallback_selectors` (`source="pack_fallback"`).
      2. Live DOM semantic & structural scoring (`source="dom_semantic_match"`).
    Always fails closed when confidence < `min_confidence` or top candidates are ambiguous.
    """
    old_sel = (old_selector or "").strip()
    if not old_sel:
        return RuntimeHealResult(
            healed=False,
            heal_status="NOT_HEALED",
            review_required=False,
            selected_selector="",
            rejected_reason="empty_old_selector",
        )

    normalized = [_normalize_element(item) for item in dom_snapshot if isinstance(item, dict)]
    visible_nodes = [node for node in normalized if node["visible"]]
    if not visible_nodes:
        return RuntimeHealResult(
            healed=False,
            heal_status="NOT_HEALED",
            review_required=False,
            selected_selector=old_sel,
            rejected_reason="empty_dom_snapshot",
        )

    # Phase 1: Pack-declared fallback_selectors take strict precedence when matched on live DOM
    for fb in fallback_selectors:
        fb_sel = (fb or "").strip()
        if not fb_sel or fb_sel == old_sel:
            continue
        matched_nodes = [n for n in visible_nodes if _selector_matches_element(fb_sel, n)]
        if matched_nodes:
            sample = matched_nodes[0]
            proposal = _build_proposal(
                old_selector=old_sel,
                new_selector=fb_sel,
                step_title=step_title,
                source="pack_fallback",
                confidence=0.92,
                reason=f"Pack ui_map fallback selector matched {len(matched_nodes)} visible element(s).",
                page_ref=page_ref,
                control_ref=control_ref,
                candidate_summary={
                    "matched_count": len(matched_nodes),
                    "tag": sample["tag"],
                    "role": sample["role"],
                    "text_excerpt": sample["text"][:80],
                },
            )
            return RuntimeHealResult(
                healed=True,
                heal_status="SELF_HEALED_PENDING_REVIEW",
                review_required=True,
                selected_selector=fb_sel,
                proposal=proposal,
                evaluated_candidates=len(matched_nodes),
            )

    # Phase 2: Live DOM semantic/structural candidate scoring
    raw_primary = _tokenize(step_title) | _tokenize(control_ref)
    primary_intent = raw_primary - _CSS_NOISE_TOKENS
    secondary_intent = _tokenize(old_sel) - _CSS_NOISE_TOKENS
    intent_tokens = primary_intent or secondary_intent or raw_primary or _tokenize(old_sel)
    old_tag = _extract_old_selector_tag(old_sel)
    exp_role = (expected_role or "").strip().lower()
    inferred_role = "" if exp_role else _infer_role_from_title(step_title)
    label_re: re.Pattern[str] | None = None
    if expected_label_pattern:
        try:
            label_re = re.compile(expected_label_pattern, re.IGNORECASE)
        except re.error:
            label_re = re.compile(re.escape(expected_label_pattern), re.IGNORECASE)

    scored: list[tuple[float, str, str, dict[str, Any]]] = []
    for node in visible_nodes:
        if node["disabled"]:
            continue
        cand_sel, stability_score, tier = _synthesize_selector(node)
        if not cand_sel or cand_sel == old_sel:
            continue

        id_semantic_text = " ".join(
            part
            for part in (
                node["data_testid"],
                node["id"],
                node["aria_label"],
                node["name"],
                " ".join(node["classes"]),
                node["href"],
            )
            if part
        )
        full_semantic_text = " ".join(
            part for part in (id_semantic_text, node["text"], node["placeholder"]) if part
        )
        raw_id_tokens = _tokenize(id_semantic_text)
        id_tokens = (raw_id_tokens - _CSS_NOISE_TOKENS) or raw_id_tokens
        raw_all_tokens = _tokenize(full_semantic_text)
        node_tokens = (raw_all_tokens - _CSS_NOISE_TOKENS) or raw_all_tokens

        score = stability_score
        reasons: list[str] = [f"tier={tier}({stability_score:.2f})"]

        if intent_tokens and node_tokens:
            overlap = intent_tokens & node_tokens
            if overlap:
                id_overlap = intent_tokens & id_tokens
                denom_tokens = id_tokens if len(id_overlap) == len(overlap) and id_tokens else node_tokens
                recall = len(overlap) / max(1, min(len(intent_tokens), 3))
                precision = len(overlap) / max(1, min(len(denom_tokens), 4))
                sem_bonus = min(0.56, 0.44 * min(1.0, recall) + 0.12 * min(1.0, precision))
                if secondary_intent and (secondary_intent & node_tokens) - overlap:
                    sem_bonus = min(0.58, sem_bonus + 0.05)
                score += sem_bonus
                reasons.append(f"tokens={sorted(overlap)[:4]}({sem_bonus:.2f})")

        if exp_role:
            if node["role"] == exp_role:
                score += 0.16
                reasons.append(f"role={exp_role}(+0.16)")
            elif node["role"]:
                score -= 0.20
                reasons.append(f"role_mismatch={node['role']}(-0.20)")
        elif old_tag and node["tag"] == old_tag:
            score += 0.10
            reasons.append(f"tag={old_tag}(+0.10)")
        elif inferred_role and node["role"] == inferred_role:
            score += 0.10
            reasons.append(f"inferred_role={inferred_role}(+0.10)")

        if label_re and (label_re.search(node["aria_label"]) or label_re.search(node["text"])):
            score += 0.22
            reasons.append("label_pattern(+0.22)")

        final_conf = round(max(0.0, min(1.0, score)), 4)
        scored.append((final_conf, cand_sel, ", ".join(reasons), node))

    if not scored:
        return RuntimeHealResult(
            healed=False,
            heal_status="NOT_HEALED",
            review_required=False,
            selected_selector=old_sel,
            rejected_reason="no_viable_candidates",
            evaluated_candidates=0,
        )

    scored.sort(key=lambda row: (-row[0], row[1]))

    if allow_multi_match:
        # Collapse repeating list elements sharing the identical synthesized selector,
        # while still preserving ambiguity checks between distinct competing selectors.
        deduped: list[tuple[float, str, str, dict[str, Any]]] = []
        seen_sel: set[str] = set()
        for row in scored:
            if row[1] not in seen_sel:
                seen_sel.add(row[1])
                deduped.append(row)
        ranking = deduped
    else:
        ranking = scored

    best_conf, best_sel, best_reason, best_node = ranking[0]

    if best_conf < min_confidence:
        return RuntimeHealResult(
            healed=False,
            heal_status="NOT_HEALED",
            review_required=False,
            selected_selector=old_sel,
            rejected_reason=f"low_confidence:{best_conf:.2f}<{min_confidence:.2f}",
            evaluated_candidates=len(ranking),
        )

    if len(ranking) >= 2:
        second_conf, second_sel, _, _ = ranking[1]
        if (best_conf - second_conf) < ambiguity_margin:
            return RuntimeHealResult(
                healed=False,
                heal_status="NOT_HEALED",
                review_required=False,
                selected_selector=old_sel,
                rejected_reason=(
                    f"ambiguous_top_candidates:{best_sel}({best_conf:.2f})~={second_sel}({second_conf:.2f})"
                ),
                evaluated_candidates=len(ranking),
            )

    proposal = _build_proposal(
        old_selector=old_sel,
        new_selector=best_sel,
        step_title=step_title,
        source="dom_semantic_match",
        confidence=best_conf,
        reason=f"Live DOM semantic match succeeded ({best_reason}).",
        page_ref=page_ref,
        control_ref=control_ref,
        candidate_summary={
            "tag": best_node["tag"],
            "role": best_node["role"],
            "text_excerpt": best_node["text"][:80],
            "data_testid": best_node["data_testid"],
            "aria_label": best_node["aria_label"],
        },
    )
    return RuntimeHealResult(
        healed=True,
        heal_status="SELF_HEALED_PENDING_REVIEW",
        review_required=True,
        selected_selector=best_sel,
        proposal=proposal,
        evaluated_candidates=len(ranking),
    )


def build_pack_patch_diff(proposal: SelectorPatchProposal) -> dict[str, Any]:
    """Return a structured, human-reviewable patch suggestion for Pack `ui_map.yaml`."""
    return {
        "proposal_id": proposal.proposal_id,
        "target_file": "ui_map.yaml",
        "page_ref": proposal.page_ref,
        "control_ref": proposal.control_ref,
        "before_selector": proposal.old_selector,
        "after_selector": proposal.new_selector,
        "source": proposal.source,
        "confidence": proposal.confidence,
        "heal_status": proposal.heal_status,
        "review_required": proposal.review_required,
        "auto_mutated_disk": False,
        "audit_proof": proposal.audit_proof,
    }
