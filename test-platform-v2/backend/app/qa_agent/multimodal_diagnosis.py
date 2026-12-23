"""Phase 3: Multimodal Vision + Evidence Failure Diagnosis & 1-Click Defect Drafts.

Sends actual redacted HTTP responses, failed assertion diffs, console errors, AND
actual PNG screenshots (base64) to Gemini / VLM so the QA Agent can visually see
blank screens, 503 error pages, ad occlusion, RTL breaks, and propose locator fixes
and ready-to-submit defect drafts.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.aiqe.services.evidence_redactor import redact
from app.qa_agent.runner import load_artifact_base64
from app.services import ai_client, defect_service

_DIAGNOSIS_SYSTEM_PROMPT = """你是一名拥有 10 年经验的资深测试工程师（Senior QA Engineer AI Agent）。
你会收到某次自动化失败的完整脱敏证据：包括失败断言 Expected vs Actual、接口请求/响应摘要、浏览器控制台/网络报错、以及**实际失败页面截图（如果存在）**。

请严格输出一个 JSON 对象，包含：
{
  "root_cause_category": "PRODUCT_DEFECT | ENVIRONMENT | TEST_DATA | AUTOMATION_LOCATOR | AD_OCCLUSION | REQUIREMENT_GAP | FLAKY | UNKNOWN",
  "severity": "P0 | P1 | P2 | P3",
  "summary": "<一句话核心结论>",
  "visual_findings": ["<基于真实截图看到的具体视觉现象；若无截图写 '未提供截图'>"],
  "evidence_analysis": "<结合 HTTP 状态、业务码、断言差异和截图做出的技术分析>",
  "reproduction_steps": ["步骤1", "步骤2", "..."],
  "locator_self_heal_diff": "<仅当属于 AUTOMATION_LOCATOR 时给出建议修改的选择器/断言 diff，否则为空字符串>",
  "defect_draft": {
    "title": "<规范缺陷标题>",
    "severity": "P0 | P1 | P2 | P3",
    "description": "<含现象、预期、实际、影响范围与证据引用的完整缺陷描述>",
    "reproduction_steps": ["步骤1", "步骤2"]
  },
  "human_review_required": true
}

硬性纪律：
1. 只能依据提供的证据和截图做判断，不得编造未出现的报错或接口。
2. 若截图显示 502/503/504 或维护页，归类 ENVIRONMENT；若显示博彩/popunder 弹窗或广告层遮挡按钮，归类 AD_OCCLUSION 或 PRODUCT_DEFECT。
3. 严禁自动关闭缺陷或声称问题已修复；永远保留 human_review_required=true。
"""


class DefectDraftModel(BaseModel):
    title: str = Field(min_length=1, max_length=280)
    severity: str = "P1"
    description: str = ""
    reproduction_steps: list[str] = Field(default_factory=list)


class MultimodalDiagnosisResult(BaseModel):
    root_cause_category: str = "UNKNOWN"
    severity: str = "P2"
    summary: str = Field(min_length=1)
    visual_findings: list[str] = Field(default_factory=list)
    evidence_analysis: str = ""
    reproduction_steps: list[str] = Field(default_factory=list)
    locator_self_heal_diff: str = ""
    defect_draft: DefectDraftModel
    human_review_required: bool = True


def _deterministic_diagnosis(
    failed_cases: list[dict[str, Any]],
    evidence_snippets: list[dict[str, Any]],
    has_screenshot: bool,
) -> dict[str, Any]:
    """Structured deterministic fallback when AI provider is offline/unconfigured."""
    first = failed_cases[0]
    code = str(first.get("error_code") or "")
    reasons = list(first.get("reasons") or [])
    reason_text = "; ".join(reasons) if reasons else "断言失败或执行阻塞"

    category = "PRODUCT_DEFECT"
    severity = "P1"
    if code in {"NETWORK_ERROR", "BROWSER_ERROR", "DYNAMIC_DATA_UNAVAILABLE"} or any("503" in r or "502" in r for r in reasons):
        category, severity = "ENVIRONMENT", "P1"
    elif code == "ADS_COMPLIANCE_VIOLATION":
        category, severity = "AD_OCCLUSION", "P0"
    elif code in {"AUTH_UNAVAILABLE", "EMPTY_PATROL_CONFIG"}:
        category, severity = "TEST_DATA", "P2"
    elif "locator" in reason_text.lower() or "selector" in reason_text.lower():
        category, severity = "AUTOMATION_LOCATOR", "P2"

    title = f"[{first.get('platform', 'qa').upper()}] {first.get('case_id')} {first.get('title')} 异常 ({category})"
    steps = [
        f"执行用例 {first.get('case_id')}（{first.get('title')}）",
        f"观察实际结果：{reason_text[:300]}",
        "核对关联证据文件与截图",
    ]
    return {
        "root_cause_category": category,
        "severity": severity,
        "summary": f"{first.get('case_id')} 失败：{reason_text[:200]}",
        "visual_findings": ["已采集失败截图（当前为规则兜底诊断；接入 Gemini 后可自动视觉读图分析）"] if has_screenshot else ["本次失败步骤无页面截图"],
        "evidence_analysis": f"基于确定性执行证据（共 {len(evidence_snippets)} 份）归纳：{reason_text}",
        "reproduction_steps": steps,
        "locator_self_heal_diff": "",
        "defect_draft": {
            "title": title[:280],
            "severity": severity,
            "description": f"失败用例：{first.get('case_id')} - {first.get('title')}\n失败原因：{reason_text}\n归类建议：{category}",
            "reproduction_steps": steps,
        },
        "human_review_required": True,
        "model_meta": {"provider": "deterministic_rules", "model": "fallback-v1", "multimodal_used": False},
    }


def _load_latest_pass_baseline(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    suite_id: str | None,
    exclude_run_id: str,
    target_case_ids: set[str],
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """Fetch the most recent PASS run of the same suite for before/after regression comparison."""
    if not suite_id:
        return None, None
    from sqlalchemy import select
    from app.models.qa_agent import QaAgentRun

    prev = db.scalar(
        select(QaAgentRun)
        .where(
            QaAgentRun.project_id == int(project_id),
            QaAgentRun.pack_slug == pack_slug,
            QaAgentRun.suite_id == suite_id,
            QaAgentRun.outcome == "PASS",
            QaAgentRun.id != exclude_run_id,
        )
        .order_by(QaAgentRun.created_at.desc())
        .limit(1)
    )
    if prev is None:
        return None, None

    matched_cases = [
        {"case_id": c.get("case_id"), "title": c.get("title"), "outcome": c.get("outcome"), "detail": c.get("detail")}
        for c in (prev.cases_json or [])
        if c.get("case_id") in target_case_ids
    ]
    baseline_img: dict[str, str] | None = None
    for art in prev.artifacts_json or []:
        if art.get("step_id") in target_case_ids and str(art.get("mime_type") or "").startswith("image/"):
            b64 = load_artifact_base64(str(art.get("path") or ""))
            if b64:
                baseline_img = {"mime_type": str(art.get("mime_type")), "data_base64": b64}
                break
    return {
        "baseline_pass_run_id": prev.id,
        "baseline_finished_at": prev.finished_at.isoformat() if prev.finished_at else None,
        "matched_pass_cases": matched_cases[:5],
        "has_baseline_screenshot": baseline_img is not None,
    }, baseline_img


def diagnose_run_failures(
    db: Session,
    project_id: int,
    *,
    run_id: str,
    pack_slug: str,
    suite_name: str,
    cases: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
    case_id: str | None = None,
    suite_id: str | None = None,
) -> dict[str, Any]:
    """Run multimodal Gemini/DeepSeek/LLM diagnosis against failed cases + screenshots + historical PASS baseline."""
    failed_cases = [
        c for c in cases
        if c.get("outcome") in {"FAIL", "BLOCKED"} and (not case_id or c.get("case_id") == case_id)
    ]
    if not failed_cases:
        return {
            "root_cause_category": "NONE",
            "severity": "P3",
            "summary": "本次运行没有失败或阻塞用例，无需故障诊断。",
            "visual_findings": [],
            "evidence_analysis": "所有执行项均已通过。",
            "reproduction_steps": [],
            "locator_self_heal_diff": "",
            "defect_draft": None,
            "human_review_required": False,
            "model_meta": {"provider": "none", "model": "none", "multimodal_used": False},
        }

    target_case_ids = {c["case_id"] for c in failed_cases[:5]}
    evidence_snippets: list[dict[str, Any]] = []
    images: list[dict[str, str]] = []
    evidence_refs: list[str] = []

    for art in artifacts:
        if art.get("step_id") not in target_case_ids:
            continue
        evidence_refs.append(f"{run_id}:{art.get('id')}:{art.get('name')}")
        mime = str(art.get("mime_type") or "")
        path = str(art.get("path") or "")
        if mime.startswith("image/") and len(images) < 2 and path:
            b64 = load_artifact_base64(path)
            if b64:
                images.append({"mime_type": mime, "data_base64": b64})
        elif mime == "application/json" and path and len(evidence_snippets) < 10:
            p = Path(path)
            if p.is_file():
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    evidence_snippets.append(
                        {
                            "artifact_id": art.get("id"),
                            "step_id": art.get("step_id"),
                            "kind": art.get("kind"),
                            "content": redact(raw),
                        }
                    )
                except (OSError, ValueError):
                    evidence_snippets.append({"kind": "unavailable", "reason": "JSON_EVIDENCE_UNREADABLE"})

    # Attach latest historical PASS snapshot for before/after regression comparison
    baseline_info, baseline_img = _load_latest_pass_baseline(
        db,
        project_id=project_id,
        pack_slug=pack_slug,
        suite_id=suite_id,
        exclude_run_id=run_id,
        target_case_ids=target_case_ids,
    )
    if baseline_img and len(images) < 3:
        images.append(baseline_img)

    prompt_payload = {
        "run_id": run_id,
        "pack_slug": pack_slug,
        "suite_name": suite_name,
        "failed_cases": failed_cases[:5],
        "evidence_snippets": evidence_snippets,
        "historical_pass_baseline": baseline_info,
        "screenshot_count": len(images),
        "screenshot_note": "最后一张截图（若 historical_pass_baseline.has_baseline_screenshot=true）为历史最近一次 PASS 基准截图，请对比差异。" if baseline_img else "",
    }

    try:
        resp = ai_client.chat_completions_full(
            db,
            project_id,
            system_prompt=_DIAGNOSIS_SYSTEM_PROMPT,
            user_message=json.dumps(prompt_payload, ensure_ascii=False)[:24000],
            max_tokens=2500,
            temperature=0.1,
            json_mode=True,
            images=images or None,
        )
        parsed = ai_client.parse_json_object(resp["content"])
        validated = MultimodalDiagnosisResult.model_validate(parsed).model_dump()
        validated["evidence_refs"] = evidence_refs
        validated["baseline_pass_run_id"] = baseline_info["baseline_pass_run_id"] if baseline_info else None
        validated["model_meta"] = {
            "provider": resp.get("model_provider", ""),
            "model": resp.get("model_name", ""),
            "usage": resp.get("usage", {}),
            "multimodal_used": bool(images),
            "screenshot_count": len(images),
            "baseline_compared": bool(baseline_info),
        }
        return validated
    except (ai_client.AiClientUnavailableError, ai_client.AiClientResponseError, ValidationError):
        fallback = _deterministic_diagnosis(failed_cases, evidence_snippets, bool(images))
        fallback["evidence_refs"] = evidence_refs
        fallback["baseline_pass_run_id"] = baseline_info["baseline_pass_run_id"] if baseline_info else None
        return fallback


def submit_defect_from_diagnosis(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    title: str,
    description: str,
    severity: str,
    reproduction_steps: list[str],
    evidence_refs: list[str],
) -> dict[str, Any]:
    """L2 human-confirmed action: create a real Defect in the existing defect tracker."""
    from app.models.defect import Defect

    defect_code = defect_service._generate_defect_id(db, project_id)
    row = Defect(
        project_id=project_id,
        defect_id=defect_code,
        title=title[:290],
        description=description,
        severity=severity if severity in {"P0", "P1", "P2", "P3"} else "P1",
        status="open",
        aiqe_run_id=run_id,
        reproduction_steps_json=list(reproduction_steps),
        evidence_refs_json=list(evidence_refs),
        is_draft=False,
        creator_id=user_id,
    )
    db.add(row)
    db.flush()
    return defect_service._defect_to_dict(row)
