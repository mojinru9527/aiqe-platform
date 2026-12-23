"""Senior QA Evaluator Service: Review, Freeze/Dispatch, Risk Waiver, and KB Evolution."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.models.eval_set import EvalItem, EvalSet, EvalWaiver, KnowledgePatch
from app.models.knowledge import KnowledgeSource
from app.services.eval import evidence, news_evidence
from app.services.eval.eval_scorer import (
    ALL_7_DIMENSIONS,
    DIMENSION_LABELS,
    score_eval_set_quality,
    score_release_readiness,
)
from app.services.knowledge import business_kb_service


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _item_to_dict(item: EvalItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "eval_set_id": item.eval_set_id,
        "item_code": item.item_code,
        "dimension": item.dimension,
        "dimension_label": DIMENSION_LABELS.get(item.dimension, item.dimension),
        "priority": item.priority,
        "is_hard_gate": bool(item.is_hard_gate),
        "title": item.title,
        "source_trace": _loads(item.source_trace_json, {}),
        "preconditions": item.preconditions,
        "target_clients": _loads(item.target_clients_json, []),
        "execution_mode": item.execution_mode,
        "executable_spec": _loads(item.executable_spec_json, {}),
        "oracle": _loads(item.oracle_json, {}),
        "review_action": item.review_action,
        "review_note": item.review_note,
        "latest_run_id": item.latest_run_id,
        "execution_outcome": item.execution_outcome,
        "execution_summary": _loads(item.execution_summary_json, {}),
    }


def _waiver_to_dict(w: EvalWaiver) -> dict[str, Any]:
    return {
        "id": w.id,
        "eval_set_id": w.eval_set_id,
        "eval_item_id": w.eval_item_id,
        "waiver_type": w.waiver_type,
        "priority_at_waive": w.priority_at_waive,
        "business_reason": w.business_reason,
        "approver_name": w.approver_name,
        "created_by": w.created_by,
        "linked_defect_id": w.linked_defect_id,
        "expires_at": w.expires_at.isoformat() if w.expires_at else None,
        "status": w.status,
        "created_at": w.created_at.isoformat() if w.created_at else None,
    }


def _patch_to_dict(p: KnowledgePatch) -> dict[str, Any]:
    return {
        "id": p.id,
        "project_id": p.project_id,
        "eval_set_id": p.eval_set_id,
        "target_version": p.target_version,
        "trigger_source": p.trigger_source,
        "operation": p.operation,
        "target_source_id": p.target_source_id,
        "card_type": p.card_type,
        "proposed_title": p.proposed_title,
        "proposed_content": p.proposed_content,
        "reason": p.reason,
        "status": p.status,
        "applied_by": p.applied_by,
        "applied_at": p.applied_at.isoformat() if p.applied_at else None,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def _compute_eval_set_hash(eval_set: EvalSet, items: list[EvalItem]) -> str:
    canonical = {
        "eval_set_id": eval_set.id,
        "project_id": eval_set.project_id,
        "version_task_id": eval_set.version_task_id,
        "environment": "test",
        "approved_by": eval_set.approved_by,
        "source_refs": _loads(eval_set.source_refs_json, {}),
        "ambiguities": _loads(eval_set.ambiguities_json, []),
        "exclusions": _loads(eval_set.exclusions_json, []),
        "pack_slug": eval_set.pack_slug,
        "target_version": eval_set.target_version,
        "scope_profile": eval_set.scope_profile,
        "items": [
            {
                "code": it.item_code,
                "dim": it.dimension,
                "prio": it.priority,
                "hard": bool(it.is_hard_gate),
                "title": it.title,
                "clients": _loads(it.target_clients_json, []),
                "preconditions": it.preconditions,
                "source_trace": _loads(it.source_trace_json, {}),
                "mode": it.execution_mode,
                "spec": _loads(it.executable_spec_json, {}),
                "oracle": _loads(it.oracle_json, {}),
            }
            for it in items
            if it.review_action != "deleted"
        ],
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _recompute_quality_score(db: Session, eval_set: EvalSet) -> dict[str, Any]:
    items = list(
        db.scalars(select(EvalItem).where(EvalItem.eval_set_id == eval_set.id).order_by(EvalItem.id.asc())).all()
    )
    refs = _loads(eval_set.source_refs_json, {})
    acs = refs.get("acs") or []
    if "strategy" in refs:
        refs["strategy"]["order"] = [
            i.item_code for i in sorted(items, key=lambda row: row.priority) if i.review_action != "deleted"
        ]
        eval_set.source_refs_json = json.dumps(refs, ensure_ascii=False)
    ac_ids = [str(a.get("id")) for a in acs if isinstance(a, dict) and a.get("id")]
    quality = score_eval_set_quality(
        [_item_to_dict(it) for it in items],
        ac_ids=ac_ids,
        scope_profile=eval_set.scope_profile,
        expected_impact_modules=refs.get("impact_modules"),
    )
    eval_set.quality_score = float(quality["total_score"])
    eval_set.quality_breakdown_json = json.dumps(quality, ensure_ascii=False)
    db.flush()
    return quality


def recompute_release_readiness(db: Session, eval_set: EvalSet) -> dict[str, Any]:
    items = list(
        db.scalars(select(EvalItem).where(EvalItem.eval_set_id == eval_set.id).order_by(EvalItem.id.asc())).all()
    )
    waivers = list(
        db.scalars(select(EvalWaiver).where(EvalWaiver.eval_set_id == eval_set.id)).all()
    )
    from app.services.eval.manual import valid
    checked_files: dict[str, bool] = {}
    for item in items:
        if item.execution_outcome != "PASS" or item.review_action == "deleted":
            continue
        data = _loads(item.execution_summary_json, {})
        # Historical summaries could be submitted by a client, including spoofed run IDs.
        manual = item.execution_mode == "manual_only"
        if not manual:
            records = data.get("records", [])
            if [r.get("client") for r in records] != _clients(item):
                item.execution_outcome = "BLOCKED"
            for row in records:
                if row.get("outcome") != "PASS":
                    item.execution_outcome = "BLOCKED"
                    continue
                if row.get("probe"):
                    if not _verified_probe(item, row, data) or not news_evidence.artifacts_valid(
                        eval_set, row, checked_files
                    ):
                        row.update(outcome="BLOCKED",reason="采集记录或截图校验失败，请复测")
                        item.execution_outcome = "BLOCKED"
                elif not row.get("run_id") or not evidence.supported_checks(_loads(item.oracle_json, {}).get("checks")):
                    item.execution_outcome = "BLOCKED"
            if item.execution_outcome == "BLOCKED":
                item.execution_summary_json = json.dumps(data,ensure_ascii=False)
        if (manual and not valid(eval_set, item, data.get("history", []), _clients(item), checked_files)) or (
            not manual and (not eval_set.eval_set_hash or data.get("verified_hash") != eval_set.eval_set_hash)
        ):
            item.execution_outcome = "BLOCKED"
    res = score_release_readiness(
        [_item_to_dict(it) for it in items],
        [_waiver_to_dict(w) for w in waivers],
    )
    res["evidence_version"] = 2
    if eval_set.eval_set_hash and _compute_eval_set_hash(eval_set, items) != eval_set.eval_set_hash:
        res["baseline_error"] = "冻结摘要与当前定义不符，请创建复测草稿"
        if res["release_verdict"] in {"GO", "CONDITIONAL_GO"}:
            res["release_verdict"] = "BLOCKED"
    # Auto-mark expired waivers in DB
    expired_ids = set(res.get("expired_waiver_ids") or [])
    if expired_ids:
        for w in waivers:
            if w.id in expired_ids and w.status == "active":
                w.status = "expired"
                # Flip waived item back to FAIL so expired technical debt re-surfaces!
                for it in items:
                    if it.id == w.eval_item_id and it.execution_outcome == "WAIVED_FAIL":
                        it.execution_outcome = "FAIL"

    eval_set.release_score = float(res["release_score"])
    eval_set.release_verdict = str(res["release_verdict"])
    eval_set.release_breakdown_json = json.dumps(res, ensure_ascii=False)
    db.flush()
    return res


def _refresh_decisions(db: Session, rows: list[EvalSet]) -> None:
    if not rows:
        return
    affected = set(db.scalars(select(EvalWaiver.eval_set_id).where(
        EvalWaiver.eval_set_id.in_([row.id for row in rows]),
        EvalWaiver.status == "active",
        (EvalWaiver.expires_at <= datetime.now(UTC)) | (EvalWaiver.waiver_type != "risk_waive"),
    )))
    for row in rows:
        if row.id in affected or row.release_verdict in {"GO", "CONDITIONAL_GO"}:
            recompute_release_readiness(db, row)


def serialize_eval_set_detail(db: Session, eval_set: EvalSet) -> dict[str, Any]:
    _refresh_decisions(db, [eval_set])
    items = list(
        db.scalars(select(EvalItem).where(EvalItem.eval_set_id == eval_set.id).order_by(EvalItem.id.asc())).all()
    )
    waivers = list(
        db.scalars(select(EvalWaiver).where(EvalWaiver.eval_set_id == eval_set.id).order_by(EvalWaiver.id.desc())).all()
    )
    patches = list(
        db.scalars(
            select(KnowledgePatch)
            .where(KnowledgePatch.project_id == eval_set.project_id, KnowledgePatch.eval_set_id == eval_set.id)
            .order_by(KnowledgePatch.id.desc())
        ).all()
    )
    return {
        "id": eval_set.id,
        "project_id": eval_set.project_id,
        "version_task_id": eval_set.version_task_id,
        "pack_slug": eval_set.pack_slug,
        "target_version": eval_set.target_version,
        "title": eval_set.title,
        "scope_profile": eval_set.scope_profile,
        "status": eval_set.status,
        "eval_set_hash": eval_set.eval_set_hash,
        "source_refs": _loads(eval_set.source_refs_json, {}),
        "quality_score": eval_set.quality_score,
        "quality_breakdown": _loads(eval_set.quality_breakdown_json, {}),
        "ambiguities": _loads(eval_set.ambiguities_json, []),
        "exclusions": _loads(eval_set.exclusions_json, []),
        "release_score": eval_set.release_score,
        "release_verdict": eval_set.release_verdict,
        "release_breakdown": _loads(eval_set.release_breakdown_json, {}),
        "approved_by": eval_set.approved_by,
        "approved_at": eval_set.approved_at.isoformat() if eval_set.approved_at else None,
        "created_at": eval_set.created_at.isoformat() if eval_set.created_at else None,
        "items": [_item_to_dict(it) for it in items],
        "waivers": [_waiver_to_dict(w) for w in waivers],
        "knowledge_patches": [_patch_to_dict(p) for p in patches],
    }


def list_eval_sets(db: Session, project_id: int, *, limit: int = 30) -> list[dict[str, Any]]:
    rows = list(
        db.scalars(
            select(EvalSet)
            .where(EvalSet.project_id == project_id)
            .order_by(EvalSet.id.desc())
            .limit(max(1, min(limit, 100)))
        ).all()
    )
    _refresh_decisions(db, rows)
    return [
        {
            "id": r.id,
            "pack_slug": r.pack_slug,
            "target_version": r.target_version,
            "title": r.title,
            "scope_profile": r.scope_profile,
            "status": r.status,
            "quality_score": r.quality_score,
            "release_score": r.release_score,
            "release_verdict": r.release_verdict,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def get_eval_set_detail(db: Session, project_id: int, eval_set_id: int) -> dict[str, Any]:
    row = db.get(EvalSet, eval_set_id)
    if row is None or int(row.project_id) != int(project_id):
        raise LookupError(f"评测集 #{eval_set_id} 不存在")
    return serialize_eval_set_detail(db, row)


def update_eval_item(
    db: Session,
    project_id: int,
    eval_set_id: int,
    item_id: int,
    *,
    title: str | None = None,
    priority: str | None = None,
    is_hard_gate: bool | None = None,
    target_clients: list[str] | None = None,
    execution_mode: str | None = None,
    oracle: dict[str, Any] | None = None,
    review_action: str | None = None,
    review_note: str | None = None,
    propose_kb_patch: bool = False,
) -> dict[str, Any]:
    eval_set = _locked_set(db, project_id, eval_set_id)
    if eval_set.scope_profile == "mobile_h5" or _loads(eval_set.source_refs_json, {}).get("required_stages") or _loads(eval_set.source_refs_json, {}).get("care"):
        raise ValueError("固定的双端验收集或业务核验计划不能修改")
    if eval_set.status in {"approved_frozen", "running", "completed"}:
        raise ValueError("评测集已冻结或执行中，禁止直接修改条目内容")

    item = db.get(EvalItem, item_id, populate_existing=True)
    if item is None or int(item.eval_set_id) != int(eval_set_id):
        raise LookupError(f"评测项 #{item_id} 不存在")

    strategy = _loads(eval_set.source_refs_json, {}).get("strategy", {})
    if any(r["item_code"] == item.item_code for r in strategy.get("risks", [])):
        raise ValueError("变更回归项须保留原始范围及口径，请重新生成")
    if any(item.item_code in r["supports"] for r in strategy.get("risks", [])) and (
        review_action == "deleted" or (priority and priority > item.priority)
        or (item.is_hard_gate and is_hard_gate is False)
    ):
        raise ValueError("不能删除或降级变更关联项")
    if execution_mode is not None:
        if execution_mode != "manual_only":
            raise ValueError("审核时仅支持转为人工核验")
        item.execution_mode = execution_mode
        item.review_action = "edited"
    if title is not None:
        item.title = title.strip()[:240]
    if priority is not None and priority in {"P0", "P1", "P2"}:
        item.priority = priority
    if is_hard_gate is not None:
        item.is_hard_gate = bool(is_hard_gate)
    if target_clients is not None:
        if not set(_loads(eval_set.source_refs_json, {}).get("requested_clients", [])) <= set(target_clients):
            raise ValueError("不能静默删除需求中的必测端，请重新生成")
        item.target_clients_json = json.dumps(target_clients, ensure_ascii=False)
    if oracle is not None:
        if not evidence.supported_checks(oracle.get("checks")):
            item.execution_mode = "manual_only"
        item.oracle_json = json.dumps(oracle, ensure_ascii=False)
    if review_action is not None and review_action in {"keep", "edited", "deleted", "added_by_human"}:
        item.review_action = review_action
    elif title is not None or oracle is not None or priority is not None:
        item.review_action = "edited"
    if review_note is not None:
        item.review_note = review_note.strip()

    if propose_kb_patch:
        trace = _loads(item.source_trace_json, {})
        kb_ids = trace.get("kb_source_ids") or []
        db.add(
            KnowledgePatch(
                project_id=project_id,
                eval_set_id=eval_set.id,
                target_version=eval_set.target_version,
                trigger_source="eval_review_feedback",
                operation="supersede" if item.review_action == "deleted" else "update",
                target_source_id=int(kb_ids[0]) if kb_ids else None,
                card_type="business_rule",
                proposed_title=item.title[:180],
                proposed_content=json.dumps(_loads(item.oracle_json, {}), ensure_ascii=False),
                reason=item.review_note or f"人工审核评测项 {item.item_code} ({item.review_action}) 触发知识纠偏",
                status="pending",
            )
        )

    db.flush()
    _recompute_quality_score(db, eval_set)
    return serialize_eval_set_detail(db, eval_set)


def add_human_eval_item(
    db: Session,
    project_id: int,
    eval_set_id: int,
    *,
    dimension: str,
    title: str,
    priority: str = "P1",
    is_hard_gate: bool = False,
    preconditions: str = "",
    target_clients: list[str] | None = None,
    execution_mode: str = "react_agent",
    instruction: str = "",
    oracle_expected: str = "",
    oracle_checks: list[str] | None = None,
    propose_kb_patch: bool = False,
) -> dict[str, Any]:
    eval_set = _locked_set(db, project_id, eval_set_id)
    if eval_set.status in {"approved_frozen", "running", "completed"}:
        raise ValueError("评测集已冻结或执行中，禁止新增条目")
    if eval_set.scope_profile == "mobile_h5" or _loads(eval_set.source_refs_json, {}).get("required_stages") or _loads(eval_set.source_refs_json, {}).get("care"):
        raise ValueError("固定的双端验收集不能增加条目")
    if execution_mode not in {"manual_only", "react_agent"}:
        raise ValueError("请使用已绑定采集器的验收计划或人工核验")
    if execution_mode == "react_agent" and not evidence.supported_checks(oracle_checks):
        execution_mode = "manual_only"
    if dimension not in ALL_7_DIMENSIONS:
        raise ValueError(f"dimension 必须为 {ALL_7_DIMENSIONS} 之一")

    existing = list(db.scalars(select(EvalItem).where(EvalItem.eval_set_id == eval_set_id)).all())
    code = f"EV-{len(existing) + 1:03d}"
    oracle = {"expected": oracle_expected.strip(), "checks": list(oracle_checks or [])}
    item = EvalItem(
        eval_set_id=eval_set.id,
        item_code=code,
        dimension=dimension,
        priority=priority if priority in {"P0", "P1", "P2"} else "P1",
        is_hard_gate=bool(is_hard_gate) or priority == "P0",
        title=title.strip()[:240],
        source_trace_json=json.dumps({"ac_ref": "HUMAN", "added_by_review": True}, ensure_ascii=False),
        preconditions=preconditions.strip(),
        target_clients_json=json.dumps(target_clients or ["desktop_chromium"], ensure_ascii=False),
        execution_mode=execution_mode,
        executable_spec_json=json.dumps({"instruction": instruction.strip() or title.strip()}, ensure_ascii=False),
        oracle_json=json.dumps(oracle, ensure_ascii=False),
        review_action="added_by_human",
    )
    db.add(item)
    if propose_kb_patch:
        db.add(
            KnowledgePatch(
                project_id=project_id,
                eval_set_id=eval_set.id,
                target_version=eval_set.target_version,
                trigger_source="eval_review_feedback",
                operation="add",
                card_type="business_rule",
                proposed_title=f"人工补充规则：{title.strip()[:120]}",
                proposed_content=f"前置条件：{preconditions}\n预期 Oracle：{oracle_expected}",
                reason="评测集人工审核阶段手补遗漏边界/业务规则",
                status="pending",
            )
        )
    db.flush()
    _recompute_quality_score(db, eval_set)
    return serialize_eval_set_detail(db, eval_set)


def create_retest_draft(
    db: Session, project_id: int, eval_set_id: int, *, user_id: int,
    revised_item: int | None = None, patch: KnowledgePatch | None = None,
) -> dict[str, Any]:
    """Copy definitions only. A changed prose oracle must be checked by a human."""
    source = _locked_set(db, project_id, eval_set_id)
    if source.status not in {"completed", "running", "approved_frozen"}:
        raise ValueError("只能从已冻结的评测集创建复测草稿")
    refs = _loads(source.source_refs_json, {})
    refs.update(parent_eval_set_id=source.id, parent_hash=source.eval_set_hash,
                revision_patch_id=patch.id if patch else None)
    draft = EvalSet(
        project_id=project_id, pack_slug=source.pack_slug, version_task_id=source.version_task_id,
        title=f"复测 #{source.id} · {source.title}"[:240], target_version=source.target_version,
        scope_profile="lite" if patch and source.scope_profile == "mobile_h5" else source.scope_profile,
        created_by=user_id, ambiguities_json=source.ambiguities_json,
        exclusions_json=source.exclusions_json, source_refs_json=json.dumps(refs, ensure_ascii=False),
    )
    db.add(draft)
    db.flush()
    fields = ("item_code", "dimension", "priority", "is_hard_gate", "title", "source_trace_json",
              "preconditions", "target_clients_json", "execution_mode", "executable_spec_json", "oracle_json")
    items = list(db.scalars(select(EvalItem).where(
        EvalItem.eval_set_id == source.id, EvalItem.review_action != "deleted",
    ).order_by(EvalItem.id)))
    if revised_item is not None and not any(it.id == revised_item for it in items):
        raise ValueError("无法关联口径变更的原始条目")
    for old in items:
        new = EvalItem(eval_set_id=draft.id, **{key: getattr(old, key) for key in fields})
        if patch and old.id == revised_item:
            if old.execution_mode == "news_evidence":
                phase = _loads(old.executable_spec_json, {}).get("stage")
                refs["required_stages"] = [s for s in refs["required_stages"] if s != phase]
                draft.source_refs_json = json.dumps(refs,ensure_ascii=False)
            new.execution_mode = "manual_only"
            new.oracle_json = json.dumps({"expected": patch.proposed_content, "checks": []}, ensure_ascii=False)
            new.review_note = f"知识变更 #{patch.id} 已审核，新口径须重新核验"
        db.add(new)
    db.flush()
    if patch and refs.get("care"):
        from app.services.eval import care
        revised=db.scalars(select(EvalItem).where(EvalItem.eval_set_id==draft.id).order_by(EvalItem.id))
        refs["care"]["signature"]=care.signature([_item_to_dict(i) for i in revised])
        draft.source_refs_json=json.dumps(refs,ensure_ascii=False)
    _recompute_quality_score(db, draft)
    return serialize_eval_set_detail(db, draft)


def _clients(item: EvalItem, extra: list[str] | None = None) -> list[str]:
    declared = _loads(item.target_clients_json, [])
    clients = [v.strip() for v in [*declared, *(extra or [])] if v.strip()]
    return list(dict.fromkeys(clients)) or ["desktop_chromium"]


def _launch(db: Session, es: EvalSet, it: EvalItem, client: str, user_id: int, async_mode: bool) -> dict:
    from app.qa_agent import mobile_devices, service as qa_service

    spec = _loads(it.executable_spec_json, {})
    oracle = _loads(it.oracle_json, {})
    if it.execution_mode == "mobile_probe":
        from app.services.eval.mobile_h5 import business_checks, store_screenshots

        path = spec.get("h5_route")
        visit = mobile_devices.visit_browser_on_client(
            str(spec["url"]), client_target=client, owner=f"eval:{es.id}:{it.id}",
            timeout_seconds=40, news=path == "/q/news",
        )
        result = evidence.probe_result(client, visit, oracle)
        if not path and visit.get("final_url") and visit["final_url"].rstrip("/") != str(spec["url"]).rstrip("/"):
            result["assertions"].append(evidence.check("目标页面",False,True))
            result["outcome"]="FAIL"
        if path:
            extra, details = business_checks(visit, path, es.pack_slug)
            shots = store_screenshots(es.project_id, es.id, visit)
            needed = {"initial", "switched", "returned"} if path == "/q/news" else {"initial"}
            extra.append(evidence.check("页面截图完整", True if set(shots) == needed else None, True))
            result["assertions"].extend(extra)
            result["outcome"] = evidence.aggregate([check["status"] for check in result["assertions"]])
            layout = visit.get("mobile_checks") or {}
            result["device"] = {
                **details,
                "screenshots": shots,
                "pending_hosts": layout.get("pending_hosts"),
                "model": (visit.get("client_evidence") or {}).get("device_model"),
                "width": layout.get("viewport_width"),
                "pending_images": layout.get("pending_visible_images"),
                "errors": (visit.get("console_errors") or [])[:12],
                "resources": (visit.get("failed_requests") or [])[:50],
                "cancelled": visit.get("cancelled_requests"),
            }
        return {**result, "probe": True}
    target = "desktop_chromium" if client == "api" else client
    if it.execution_mode == "suite_step":
        run = qa_service.launch_suite_run(
            db, project_id=es.project_id, user_id=user_id, pack_slug=es.pack_slug,
            suite_id=str(spec["suite_id"]), mode="eval_set", async_mode=async_mode,
            extra_vars={"client_target": target, "eval_set_id": str(es.id)},
        )
    elif it.execution_mode == "react_agent":
        instruction = (f"{spec.get('instruction') or it.title}\n前置条件：{it.preconditions}\n"
                       f"验收标准：{json.dumps(oracle, ensure_ascii=False)}")
        run = qa_service.launch_agent_task(
            db, project_id=es.project_id, user_id=user_id, pack_slug=es.pack_slug,
            instruction=instruction, environment="test", async_mode=async_mode, client_target=target,
        )
    else:
        raise ValueError("未知执行方式")
    if not run.get("id"):
        return {"outcome": "BLOCKED", "reason": "派发未返回运行编号"}
    return {"run_id": str(run["id"]), "outcome": "NOT_RUN"}


def _save_records(it: EvalItem, records: list[dict], digest: str) -> None:
    ids = [r["run_id"] for r in records if r.get("run_id")]
    it.latest_run_id = ids[-1] if ids else None
    it.execution_summary_json = json.dumps({
        "clients": _clients(it), "records": records, "run_ids": ids, "verified_hash": digest,
    }, ensure_ascii=False)


def _locked_set(db: Session, project_id: int, eval_set_id: int) -> EvalSet:
    db.flush()
    row = db.get(EvalSet, eval_set_id, with_for_update=True, populate_existing=True)
    if row is None or row.project_id != project_id:
        raise LookupError(f"评测集 #{eval_set_id} 不存在")
    return row


def approve_and_dispatch_eval_set(
    db: Session,
    project_id: int,
    eval_set_id: int,
    *,
    user_id: int,
    async_mode: bool = True,
    client_override: str | None = None,
    client_targets: list[str] | None = None,
    dry_run_dispatch: bool = False,
) -> dict[str, Any]:
    es = _locked_set(db, project_id, eval_set_id)
    if es.status in {"running", "completed"} or (es.status == "approved_frozen" and dry_run_dispatch):
        return {**serialize_eval_set_detail(db, es), "dispatched_runs": []}
    if es.status not in {"in_review", "approved_frozen"}:
        raise ValueError("当前状态不允许批准派发")
    items = list(db.scalars(select(EvalItem).where(
        EvalItem.eval_set_id == es.id, EvalItem.review_action != "deleted",
    ).order_by(EvalItem.id).execution_options(populate_existing=True)))
    if not items:
        raise ValueError("评测集内没有有效的评测项，无法批准派发")
    if not 80 <= es.quality_score <= 100 or _loads(es.quality_breakdown_json, {}).get("missing_ac_ids"):
        raise ValueError("冻结要求质量分至少 80 且覆盖全部验收条件")
    extras = client_targets or ([client_override] if client_override else [])
    if es.scope_profile == "mobile_h5":
        from app.services.eval.mobile_h5 import validate_plan

        validate_plan(es, items)
        extras = []
    refs = _loads(es.source_refs_json, {})
    for risk in refs.get("strategy", {}).get("risks", []):
        linked = next((i for i in items if i.item_code == risk["item_code"]), None)
        if (not linked or linked.priority > risk["priority"] or _clients(linked) != risk["clients"]
                or (risk["priority"] == "P0" and not linked.is_hard_gate)):
            raise ValueError("变更回归范围不完整，请重新生成")
    from app.services.eval import care
    if refs.get("care") or any(i.execution_mode=="care_evidence" for i in items):
        care.validate(refs,items,extras)
        extras=[]
    matrix = [i for i in items if i.execution_mode == "site_evidence"]
    if matrix or refs.get("site_matrix"):
        from app.services.eval import site_evidence
        if (len(matrix)!=1 or matrix[0].item_code!=refs.get("site_matrix") or _clients(matrix[0])!=["api"]
                or matrix[0].priority!="P0" or not matrix[0].is_hard_gate
                or _loads(matrix[0].executable_spec_json,{}).get("sites")!=site_evidence.scope(es.pack_slug)
                or not set(extras)<=set(refs["requested_clients"])):
            raise ValueError("多站点接口基线发生变化，请重新生成")
        extras=[]
    stages = refs.get("required_stages")
    if refs.get("generation") in {"model", "rules"}:
        for item in items:
            if item.execution_mode in ("manual_only","site_evidence"):
                continue
            if not evidence.supported_checks(_loads(item.oracle_json, {}).get("checks")):
                raise ValueError("未绑定可执行的业务断言，请转人工或重新生成")
    if stages:
        planned = [i for i in items if i.execution_mode == "news_evidence"]
        if ([_loads(i.executable_spec_json,{}).get("stage") for i in planned] != stages
                or any(_clients(i) != refs["requested_clients"] or not i.is_hard_gate for i in planned)
                or not set(extras) <= set(refs["requested_clients"])):
            raise ValueError("核验规则或目标端变化，请重新生成评测集")
        extras = []
    elif any(i.execution_mode == "news_evidence" for i in items):
        raise ValueError("缺少业务核验来源")
    frozen = es.status == "approved_frozen"
    if frozen and (_compute_eval_set_hash(es, items) != es.eval_set_hash or any(
        _clients(it, extras) != _clients(it) for it in items if it.execution_mode != "manual_only"
    )):
        raise ValueError("冻结内容或目标端已变化，请创建新评测集")

    # Claim once, before any launcher (which can commit its own transaction).
    state = "approved_frozen" if dry_run_dispatch else "running"
    claimed = db.execute(update(EvalSet).where(
        EvalSet.id == es.id, EvalSet.status == es.status,
    ).values(status=state).execution_options(synchronize_session=False))
    db.refresh(es)
    if not isinstance(claimed, CursorResult) or claimed.rowcount != 1:
        return {**serialize_eval_set_detail(db, es), "dispatched_runs": []}
    auto = [it for it in items if it.execution_mode != "manual_only"]
    if not frozen:
        for it in auto:
            original = _loads(it.target_clients_json, [])
            targets = list(dict.fromkeys((["api"] if "api" in original else []) + _clients(it, extras)))
            it.target_clients_json = json.dumps(targets, ensure_ascii=False)
        es.approved_by = user_id
        es.approved_at = datetime.now(UTC)
        es.eval_set_hash = _compute_eval_set_hash(es, items)
    db.flush()
    if dry_run_dispatch:
        return {**serialize_eval_set_detail(db, es), "dispatched_runs": []}

    dispatched: list[dict] = []
    snapshot: dict = {}
    if stages:
        snapshot = news_evidence.collect(es, _loads(planned[0].executable_spec_json,{}), refs["requested_clients"])
    if refs.get("care"):
        from app.services.eval.care_collectors import collect
        snapshot=collect(es, refs)
    for it in sorted(auto, key=lambda row: row.priority):
        records: list[dict] = []
        for client in _clients(it):
            try:
                if it.execution_mode == "site_evidence":
                    result = site_evidence.observe(es.pack_slug, _loads(it.executable_spec_json, {})["sites"])
                elif it.execution_mode == "care_evidence":
                    result = care.record(snapshot,it,client)
                elif it.execution_mode == "news_evidence":
                    result = news_evidence.record(snapshot, client, _loads(it.executable_spec_json, {}))
                else:
                    result = _launch(db, es, it, client, user_id, async_mode)
            except Exception as exc:
                result = {"outcome": "BLOCKED", "reason": f"派发失败 ({type(exc).__name__})"}
            record = {"item_code": it.item_code, "client": client, **result}
            if it.execution_mode in {"news_evidence","care_evidence","site_evidence"}:
                from app.services.eval.diagnosis import explain
                record["context"] = {"version":es.target_version,"environment":"test5","set_hash":es.eval_set_hash,
                                     "observed_at":datetime.now(UTC).isoformat(),
                                     "criterion":_loads(it.source_trace_json,{}).get("ac_ref")}
                case = _loads(it.executable_spec_json, {}).get("case") if it.execution_mode == "care_evidence" else None
                record["diagnosis"] = explain(record, it.title, it.priority, care_id=case)
            if result.get("probe"):
                record["proof"] = news_evidence.digest([es.eval_set_hash, it.item_code, record])
            records.append(record)
            dispatched.append(record)
            _save_records(it, records, es.eval_set_hash)
            db.flush()
        it.execution_outcome = evidence.aggregate([r["outcome"] for r in records])
    db.flush()
    if not async_mode:
        detail = sync_eval_set_runs(db, project_id, es.id)
    else:
        readiness = recompute_release_readiness(db, es)
        if not readiness["counts"]["NOT_RUN"] and not any(r.get("run_id") for r in dispatched):
            es.status = "completed"
        detail = serialize_eval_set_detail(db, es)
    return {**detail, "dispatched_runs": dispatched}


def record_item_outcome(
    db: Session,
    project_id: int,
    eval_set_id: int,
    item_id: int,
    *,
    user_id: int,
    outcome: str,
    run_id: str | None = None,
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    es = _locked_set(db, project_id, eval_set_id)
    item = db.get(EvalItem, item_id, populate_existing=True)
    if item is None or item.eval_set_id != es.id:
        raise LookupError(f"评测项 #{item_id} 不存在")
    if (es.status not in {"running", "completed"} or item.execution_mode != "manual_only"
            or item.review_action == "deleted" or run_id is not None or item.execution_outcome == "WAIVED_FAIL"):
        raise ValueError("只能回填已派发、未豁免的人工评测项")
    note = (summary or {}).get("note")
    if outcome not in {"PASS", "FAIL", "BLOCKED"} or not isinstance(note, str) or not note.strip():
        raise ValueError("必须填写人工实测结果和依据")
    previous = _loads(item.execution_summary_json, {})
    history = list(previous.get("history") or [])
    if not history and item.execution_outcome != "NOT_RUN":
        history.append({"outcome": item.execution_outcome, "note": previous.get("note"), "legacy": True})
    clients = _clients(item)
    client = (summary or {}).get("client") or (clients[0] if len(clients) == 1 else None)
    if client not in clients:
        raise ValueError("必须指定本次实测的目标端")
    entry = {"user_id": user_id, "client":client, "recorded_at": datetime.now(UTC).isoformat(), "outcome": outcome, "note": note.strip()}
    if (item.priority == "P0" or item.is_hard_gate) and any(
        h.get("outcome") == "FAIL" and h.get("client") in (None, client) for h in history
    ):
        raise ValueError("红线失败不可在原记录覆盖，请创建复测草稿并提交修复版本的新证据")
    if outcome == "PASS":
        from app.services.eval.manual import attest
        attest(db, es, item, entry, summary or {})
    history.append(entry)
    latest = {h["client"]: h for h in history if h.get("client") in clients}
    records = [latest.get(c, {"client": c, "outcome": "NOT_RUN"}) for c in clients]
    item.execution_summary_json = json.dumps({**entry, "history": history, "records": records}, ensure_ascii=False)
    item.execution_outcome = evidence.aggregate([r["outcome"] for r in records])
    db.flush()
    readiness = recompute_release_readiness(db, es)
    es.status = "running" if readiness["counts"]["NOT_RUN"] else "completed"
    db.flush()
    return serialize_eval_set_detail(db, es)


def _verified_probe(item: EvalItem, row: dict, data: dict) -> bool:
    if item.execution_mode=="care_evidence" and row.get("outcome")=="PASS":
        from app.services.eval.care_contract import complete
        spec=_loads(item.executable_spec_json,{})
        if not complete(row,spec["case"],row["client"],spec["care"],data.get("verified_hash"),race_trials=spec.get("race_trials")):
            return False
    payload = {k:v for k,v in row.items() if k != "proof"}
    return row.get("proof") == news_evidence.digest([data.get("verified_hash"), item.item_code, payload])


def _sync_records(it: EvalItem, runs: dict) -> list[dict]:
    summary = _loads(it.execution_summary_json, {})
    records = summary.get("records") or []
    ids = summary.get("run_ids") or ([it.latest_run_id] if it.latest_run_id else [])
    oracle = _loads(it.oracle_json, {})
    results = []
    for client in _clients(it):
        matches = [r for r in records if r.get("client") == client]
        row = dict(matches[0]) if len(matches) == 1 else {"client": client}
        rid = row.get("run_id")
        if rid and row.get("outcome") == "FAIL" and summary.get("verified_hash"):
            # A new attempt needs a new draft. Never erase the first failure during polling.
            results.append(row)
            continue
        if rid and ids.count(rid) == 1:
            result = evidence.run_result(runs.get(rid), client, oracle)
            row.pop("reason", None)
            row.pop("assertions", None)
            row.update(result)
        elif not (row.get("probe") is True and row.get("assertions") and _verified_probe(it, row, summary)) :
            row.update(outcome="BLOCKED", reason=row.get("reason") or "目标端缺少独立运行证据")
        results.append(row)
    # Legacy IDs can prove a failure, but cannot supply missing client provenance for a pass.
    for rid in ids:
        if not any(r.get("run_id") == rid for r in results):
            run = runs.get(rid)
            results.append({"client": "unknown", "run_id": rid, "reason": "缺少目标端映射",
                            "outcome": "FAIL" if run and run.outcome == "FAIL" else "BLOCKED"})
    return results


def sync_eval_set_runs(db: Session, project_id: int, eval_set_id: int) -> dict[str, Any]:
    from app.models.qa_agent import QaAgentRun

    es = _locked_set(db, project_id, eval_set_id)
    items = list(db.scalars(select(EvalItem).where(
        EvalItem.eval_set_id == es.id, EvalItem.review_action != "deleted",
    ).order_by(EvalItem.id).execution_options(populate_existing=True)))
    run_ids = {rid for it in items for rid in [
        it.latest_run_id, *_loads(it.execution_summary_json, {}).get("run_ids", []),
    ] if rid}
    runs = {r.id: r for r in db.scalars(select(QaAgentRun).where(
        QaAgentRun.id.in_(run_ids), QaAgentRun.project_id == project_id,
        QaAgentRun.pack_slug == es.pack_slug, QaAgentRun.environment == "test",
    ).execution_options(populate_existing=True))}
    titles = set(db.scalars(select(KnowledgePatch.proposed_title).where(
        KnowledgePatch.project_id == project_id, KnowledgePatch.eval_set_id == es.id,
    )))
    synced_count = new_defect_patches = 0
    still_running = False
    for it in items:
        if it.execution_mode == "manual_only" or it.execution_outcome == "WAIVED_FAIL":
            continue
        prior = _loads(it.execution_summary_json, {})
        if not it.latest_run_id and not prior.get("records") and not prior.get("run_ids"):
            continue
        records = _sync_records(it, runs)
        still_running |= any(r["outcome"] == "NOT_RUN" for r in records)
        mapped = evidence.aggregate([r["outcome"] for r in records])
        if mapped == "PASS" and (not es.eval_set_hash or prior.get("verified_hash") != es.eval_set_hash):
            mapped = "BLOCKED"
        if mapped != it.execution_outcome:
            synced_count += 1
            it.execution_outcome = mapped
        _save_records(it, records, prior.get("verified_hash", ""))
        if it.execution_mode == "news_evidence" and not any(
            r.get("business_outcome") == "FAIL" for r in records
        ):
            # Session failures still count towards release, but are not failed business criteria.
            continue
        phases = [phase for r in records for phase in r.get("device", {}).get("news", [])]
        content_hit = any(phase.get("shared_placeholders") for phase in phases)
        content_only = content_hit and not any(phase.get("title_mismatches") for phase in phases) and all(
            a["check"] in {"标题无占位文案", "no_placeholder_content", "占位标题数"}
            for r in records for a in r.get("assertions", []) if a.get("phase") and a["status"] == "FAIL"
        )
        prefix = "内容质量复核" if content_only else "缺陷防复发"
        title = f"{prefix}：{it.title[:120]}"
        if mapped == "FAIL" and title not in titles:
            failed = next(
                r for r in records if r["outcome"] == "FAIL"
                and (it.execution_mode != "news_evidence" or r.get("business_outcome") == "FAIL")
            )
            source = failed.get("run_id") or failed["client"]
            db.add(KnowledgePatch(
                project_id=project_id, eval_set_id=es.id, target_version=es.target_version,
                trigger_source="execution_evidence", operation="add", card_type="business_rule" if content_only else "defect_pattern",
                proposed_title=title, proposed_content=f"评测项 {it.item_code} 实测失败（{source}）。\n预期：{it.oracle_json}",
                reason=("接口已含占位标题，请核对运营配置，不据此认定客户端缺陷" if content_only
                        else f"实测运行 {source} 失败，沉淀为下版本回归防复发知识"), status="pending",
            ))
            titles.add(title)
            new_defect_patches += 1
    db.flush()
    readiness = recompute_release_readiness(db, es)
    if es.status in {"running", "completed"}:
        es.status = "running" if still_running or readiness["counts"]["NOT_RUN"] else "completed"
    detail = serialize_eval_set_detail(db, es)
    detail["sync_meta"] = {
        "synced_count": synced_count, "still_running": still_running, "new_defect_patches": new_defect_patches,
    }
    return detail



def waive_eval_item(
    db: Session,
    project_id: int,
    eval_set_id: int,
    item_id: int,
    *,
    user_id: int,
    waiver_type: str = "risk_waive",
    business_reason: str,
    approver_name: str = "",
    ttl_days: int = 14,
    linked_defect_id: int | None = None,
    auto_create_defect: bool = False,
    updated_oracle_text: str = "",
) -> dict[str, Any]:
    """Sign a TTL-bounded Risk Waiver (WAIVED_FAIL) or Spec Update (UPDATE_SPEC -> KB Patch)."""
    eval_set = _locked_set(db, project_id, eval_set_id)
    item = db.get(EvalItem, item_id, populate_existing=True)
    if item is None or int(item.eval_set_id) != int(eval_set_id):
        raise LookupError(f"评测项 #{item_id} 不存在")

    wtype = (waiver_type or "risk_waive").strip().lower()
    if wtype not in {"risk_waive", "update_spec"}:
        raise ValueError("waiver_type 必须为 risk_waive 或 update_spec")
    if not (business_reason or "").strip():
        raise ValueError("必须填写业务可接受理由或口径变更说明")

    # Iron Rule #2: P0 / hard-gate failures cannot be risk-waived!
    if wtype == "risk_waive":
        if bool(item.is_hard_gate) or item.priority == "P0":
            raise ValueError("P0 红线评测项禁止风险豁免（NO_GO），必须修复缺陷后再上线")
        if item.priority == "P1" and not (approver_name or "").strip():
            raise ValueError("P1 级失败项豁免必须填写业务/研发确认人姓名（approver_name）")

    if item.review_action == "deleted" or item.execution_outcome != "FAIL":
        raise ValueError("只有实际失败的有效评测项可申请豁免或口径变更")
    if wtype == "risk_waive" and any(
        r.get("outcome") not in {"PASS", "FAIL"} or r.get("client") == "unknown"
        or any(a.get("status") == "BLOCKED" for a in r.get("assertions", []))
        for r in _loads(item.execution_summary_json, {}).get("records", [])
    ):
        raise ValueError("存在未完成或证据不足的目标端，禁止豁免")

    # Optionally auto-create a tracked technical-debt Defect when waiving a real failure
    if wtype == "risk_waive" and auto_create_defect and linked_defect_id is None:
        from app.models.defect import Defect

        defect = Defect(
            project_id=project_id,
            defect_id=f"WAIVE-{eval_set.id}-{item.item_code}",
            title=f"[豁免转缺陷] {item.title[:240]}",
            description=(
                f"来源评测集：#{eval_set.id} {eval_set.title}（版本 {eval_set.target_version or '-'}）\n"
                f"评测项：{item.item_code}（{item.priority} / {item.dimension}）\n"
                f"业务豁免理由：{business_reason.strip()}\n"
                f"业务确认人：{approver_name.strip() or '-'}\n"
                f"豁免到期时间：{(datetime.now(UTC) + timedelta(days=max(1, min(int(ttl_days), 60)))).isoformat()}"
            ),
            severity=item.priority if item.priority in {"P0", "P1", "P2", "P3"} else "P2",
            status="open",
            creator_id=user_id,
        )
        db.add(defect)
        db.flush()
        linked_defect_id = defect.id

    if wtype == "risk_waive":
        expires_at = datetime.now(UTC) + timedelta(days=max(1, min(int(ttl_days), 60)))
        waiver = EvalWaiver(
            project_id=project_id,
            eval_set_id=eval_set.id,
            eval_item_id=item.id,
            waiver_type=wtype,
            priority_at_waive=item.priority,
            business_reason=business_reason.strip(),
            approver_name=(approver_name or "").strip(),
            created_by=user_id,
            linked_defect_id=linked_defect_id,
            expires_at=expires_at,
            status="active",
        )
        db.add(waiver)

        item.execution_outcome = "WAIVED_FAIL"

    # Iron Rule #5: UPDATE_SPEC generates a KnowledgePatch so the KB is updated for next version!
    if wtype == "update_spec":
        trace = _loads(item.source_trace_json, {})
        kb_ids = trace.get("kb_source_ids") or []
        db.add(
            KnowledgePatch(
                project_id=project_id,
                eval_set_id=eval_set.id,
                target_version=eval_set.target_version,
                trigger_source="waiver_update_spec",
                operation="update",
                target_source_id=int(kb_ids[0]) if kb_ids else None,
                card_type="business_rule",
                proposed_title=f"口径变更：{item.title[:120]}",
                proposed_content=(updated_oracle_text or business_reason).strip(),
                reason=f"[item={item.id}] 执行后确认需求口径变更（{item.item_code}）：{business_reason.strip()}",
                status="pending",
            )
        )

    db.flush()
    recompute_release_readiness(db, eval_set)
    return serialize_eval_set_detail(db, eval_set)


def list_knowledge_patches(
    db: Session,
    project_id: int,
    *,
    status: str | None = None,
    eval_set_id: int | None = None,
    limit: int = 50,
    before_id: int | None = None,
) -> list[dict[str, Any]]:
    stmt = (
        select(KnowledgePatch)
        .where(KnowledgePatch.project_id == project_id)
        .order_by(KnowledgePatch.id.desc())
        .limit(max(1, min(limit, 100)))
    )
    if before_id is not None:
        stmt = stmt.where(KnowledgePatch.id < before_id)
    if status:
        stmt = stmt.where(KnowledgePatch.status == status.strip().lower())
    if eval_set_id is not None:
        stmt = stmt.where(KnowledgePatch.eval_set_id == int(eval_set_id))
    return [_patch_to_dict(p) for p in db.scalars(stmt).all()]


def apply_knowledge_patch(
    db: Session,
    project_id: int,
    patch_id: int,
    *,
    user_id: int,
    decision: str = "apply",
) -> dict[str, Any]:
    """Apply or reject a cross-version KnowledgePatch (add/update/supersede/deprecate)."""
    patch = db.get(KnowledgePatch, patch_id, with_for_update=True, populate_existing=True)
    if patch is None or int(patch.project_id) != int(project_id):
        raise LookupError(f"知识变更草案 #{patch_id} 不存在")
    if patch.status != "pending":
        raise ValueError(f"知识变更草案 #{patch_id} 当前状态为 {patch.status}，无法重复处理")

    dec = (decision or "apply").strip().lower()
    if dec == "reject":
        patch.status = "rejected"
        patch.applied_by = user_id
        patch.applied_at = datetime.now(UTC)
        db.flush()
        return {"patch": _patch_to_dict(patch), "kb_result": None}
    if dec != "apply":
        raise ValueError("decision 必须为 apply 或 reject")

    kb_result: dict[str, Any] | None = None
    if patch.operation in {"supersede", "deprecate"} and patch.target_source_id:
        old_src = db.get(KnowledgeSource, patch.target_source_id)
        if old_src and int(old_src.project_id) == int(project_id):
            old_src.status = "superseded" if patch.operation == "supersede" else "deprecated"
            kb_result = {"updated_source_id": old_src.id, "new_status": old_src.status}
    else:
        ctype = patch.card_type if patch.card_type in business_kb_service.BUSINESS_CARD_TYPES else "business_rule"
        kb_result = business_kb_service.upsert_business_card(
            db,
            project_id,
            card_type=ctype,
            title=patch.proposed_title,
            content=patch.proposed_content or patch.reason,
            module_name=patch.target_version or "vnext",
            tags=[patch.trigger_source, patch.target_version or "active"],
            metadata={"target_version": patch.target_version, "patch_id": patch.id},
        )
        if kb_result.get("source_id") and patch.target_version:
            new_src = db.get(KnowledgeSource, kb_result["source_id"])
            if new_src:
                new_src.version = patch.target_version
                new_src.status = "indexed"
        if patch.operation == "update" and patch.target_source_id:
            old_src = db.get(KnowledgeSource, patch.target_source_id)
            if old_src and int(old_src.project_id) == int(project_id) and old_src.id != kb_result.get("source_id"):
                old_src.status = "superseded"

    patch.status = "applied"
    patch.applied_by = user_id
    patch.applied_at = datetime.now(UTC)
    db.flush()
    draft_id = None
    if patch.trigger_source == "waiver_update_spec" and patch.eval_set_id and patch.reason.startswith("[item="):
        item_id = int(patch.reason.split("]", 1)[0][6:])
        draft = create_retest_draft(db, project_id, patch.eval_set_id, user_id=user_id, revised_item=item_id, patch=patch)
        draft_id = draft["id"]
    return {"patch": _patch_to_dict(patch), "kb_result": kb_result, "retest_eval_set_id": draft_id}
