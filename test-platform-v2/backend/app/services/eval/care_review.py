"""Independent bilingual adjudication against immutable technical observations."""

import json
from datetime import datetime, UTC
from app.services.eval.care_contract import TRANSLATION, binding, complete, review_digest
from app.services.eval.planning import CHANNELS
from app.services.eval.evidence import check
from app.services.eval.news_evidence import digest


def apply(es, item, user_id, client, proof, decision, note):
    from app.services.eval.eval_service import _clients, _verified_probe

    if user_id in (es.approved_by, es.created_by) or not user_id:
        raise PermissionError("需由生成与派发人以外的双语人员复核")
    if (
        item.eval_set_id != es.id
        or es.status not in ("running", "completed")
        or item.review_action == "deleted"
        or item.execution_outcome == "WAIVED_FAIL"
        or item.execution_mode != "care_evidence"
        or client not in _clients(item)
    ):
        raise ValueError("非已执行的客服评测项或终端")
    spec = json.loads(item.executable_spec_json)
    key = spec.get("case")
    if key not in TRANSLATION["plan"] or key == "TR-20":
        raise ValueError("无翻译任务或需先确认产品口径")
    data = json.loads(item.execution_summary_json)
    matches = [r for r in data.get("records", []) if r.get("client") == client]
    if len(matches) != 1 or not es.eval_set_hash or data.get("verified_hash") != es.eval_set_hash:
        raise ValueError("批次或终端不匹配")
    row = matches[0]
    if not proof or row.get("proof") != proof or row.get("probe") is not True or not _verified_probe(item, row, data):
        raise ValueError("证据有变更，请重新加载")
    if decision not in ("approve", "reject", "revoke") or not 6 <= len(note.strip()) <= 500:
        raise ValueError("请填写具体复核依据（6 至 500 字）")
    device = row.get("device") or {}
    previous = device.get("language_review") or {}
    revoke = decision == "revoke"
    if revoke:
        if row["outcome"] != "PASS" or previous.get("approved") is not True:
            raise ValueError("只能撤回已确认的译文")
    elif row["outcome"] != "BLOCKED" or row.get("gap") != "NEEDS_REVIEW":
        raise ValueError("仅允许复核尚未裁定的语义")
    material = device.get("translation") or device
    if not (
        (material.get("source") and (material.get("incoming") or material.get("translations")))
        or (material.get("draft") and material.get("preview"))
    ):
        raise ValueError("未取得原文与译文")
    if key in TRANSLATION["pairs"]:
        ref = TRANSLATION["pairs"][key]
        pair = [ref[2], material.get("preview")]
        if (
            material.get("source") != ref[2]
            or material.get("draft") != ref[4]
            or material.get("received") != pair
            or material.get("restored") != pair
        ):
            raise ValueError("实收与原文不一致")
    semantic = [a for a in row.get("assertions", []) if a.get("check") == "语义复核"]
    if semantic != [check("语义复核", True if revoke else None, True)]:
        raise ValueError("语义结果不可覆盖")
    entry = dict(
        reviewer=user_id,
        note=note.strip(),
        decision=decision,
        recorded_at=datetime.now(UTC).isoformat(),
        evidence_sha256=review_digest(device),
        previous_proof=proof,
        binding=device.get("binding"),
    )
    device["language_review"] = {**entry, "approved": True}
    semantic[0].update(check("语义复核", True, True))
    if not complete(row, key, client, spec["care"], es.eval_set_hash):
        raise ValueError("技术断言未通过或证据不完整")
    accepted = decision == "approve"
    device["language_review"]["approved"] = accepted
    row.setdefault("review_history", []).append(entry)
    semantic[0].update(check("语义复核", None if revoke else accepted, True))
    outcome = semantic[0]["status"]
    row.update(
        outcome=outcome,
        business_outcome=outcome,
        reason={"approve": "双语复核通过", "reject": "双语复核不通过", "revoke": "复核已撤回"}[decision],
    )
    row.pop("gap", None)
    if revoke:
        row["gap"] = "NEEDS_REVIEW"
    row.pop("proof")
    row["proof"] = digest([es.eval_set_hash, item.item_code, row])
    item.execution_summary_json = json.dumps(data, ensure_ascii=False)


def review(db, project_id, set_id, item_id, user_id, **payload):
    from app.services.eval.eval_service import _locked_set, EvalItem, sync_eval_set_runs

    es = _locked_set(db, project_id, set_id)
    item = db.get(EvalItem, item_id, with_for_update=True, populate_existing=True)
    if item is None or item.eval_set_id != es.id:
        raise LookupError("评测项不存在")
    apply(es, item, user_id, **payload)
    db.flush()
    return sync_eval_set_runs(db, project_id, es.id)


def translation_packet(es, item, client):
    """Read-only handoff of a fixed pair. No raw user data, approval or synthesized reviewer."""
    from app.services.eval.eval_service import _clients, _verified_probe
    from app.services.eval.care_semantics import assess

    spec = json.loads(item.executable_spec_json)
    key = spec.get("case")
    ref = TRANSLATION["pairs"].get("TR-08" if key == "TR-25" else key)
    if (
        not ref
        or item.eval_set_id != es.id
        or item.review_action == "deleted"
        or not es.eval_set_hash
        or item.execution_mode != "care_evidence"
        or client not in _clients(item)
        or es.status not in ("running", "completed")
    ):
        raise ValueError("无有效固定译文")
    data = json.loads(item.execution_summary_json)
    rows = [r for r in data.get("records", []) if r.get("client") == client]
    if data.get("verified_hash") != es.eval_set_hash or len(rows) != 1 or not _verified_probe(item, rows[0], data):
        raise ValueError("批次或终端不匹配")
    row = rows[0]
    device = row.get("device") or {}
    pair = device if key == "TR-25" else device.get("translation") or {}
    if (
        row.get("probe") is not True
        or not row.get("proof")
        or pair.get("source") != ref[2]
        or pair.get("draft") != ref[4]
        or not pair.get("incoming")
        or not pair.get("preview")
        or device.get("semantic_assessment") != assess(key, device)
    ):
        raise ValueError("原文或语义证据有变更")
    pair_data = {
        k: pair[k]
        for k in (
            "language",
            "source",
            "incoming",
            "draft",
            "preview",
            "targets",
            "initial_preview",
            "initial_targets",
            "corrected_targets",
            "manual_correction",
            "delivered",
            "reloaded",
            "generic_portuguese",
        )
        if k in pair
    }
    expected = [ref[2], pair["preview"]]
    pair_data.update(received_exact=pair.get("received") == expected, restored_exact=pair.get("restored") == expected)
    if key == "TR-25":
        run = device.get("run")
        if not run or device.get("binding") != binding(key, client, run, es.eval_set_hash):
            raise ValueError("跨端译文未绑定本轮")
        # TR-25 records transcript counts rather than the fixed pair's receipt arrays.
        pair_data = {field: pair[field] for field in ("source", "draft", "incoming", "preview")}
        if client in CHANNELS[2:]:
            if not (
                device.get("real_device") is True
                and device.get("model")
                and str(device.get("conversation", "")).startswith(run + "-")
            ):
                raise ValueError("缺少实机对话证据")
            pair_data.update(
                received_exact=digest(device.get("before")) == digest([1, 1, 0, 1]),
                restored_exact=device.get("english") is True and digest(device.get("restored")) == digest([1, 1, 0, 1]),
                archive_exact=digest(device.get("archive_counts")) == digest([1, 1]),
            )
        elif client == CHANNELS[1] and device.get("second_context") is True and device.get("real_device") is False:
            pair_data.update(
                received_exact=type(device.get("delivered")) is int and device["delivered"] == 1,
                restored_exact=type(device.get("reloaded")) is int and device["reloaded"] == 1,
            )
        else:
            raise ValueError("跨端译文缺少独立环境")
        checks = [a["check"] for a in row["assertions"] if a.get("check") != "语义复核"]
        if sorted(checks) != sorted(["离线恢复", "跨端实收", "归档一致"]):
            raise ValueError("跨端译文技术断言不完整")
    pending = (
        row.get("outcome") == "BLOCKED"
        and row.get("gap") == "NEEDS_REVIEW"
        and pair_data["received_exact"]
        and pair_data["restored_exact"]
        and pair_data.get("archive_exact", True)
        and device["semantic_assessment"]["verdict"] != "FAIL"
        and all(a.get("status") == "PASS" for a in row["assertions"] if a.get("check") != "语义复核")
        and [a.get("status") for a in row["assertions"] if a.get("check") == "语义复核"] == ["BLOCKED"]
    )
    return dict(
        project_id=es.project_id,
        set_id=es.id,
        item_id=item.id,
        case=key,
        client=client,
        item_code=item.item_code,
        batch=es.eval_set_hash,
        proof=row["proof"],
        evidence_sha256=review_digest(device),
        material=pair_data,
        semantic=device["semantic_assessment"],
        pending_review=pending,
        bilingual_adjudication_required=True,
        technical_checks=[
            {"check": a["check"], "status": a["status"]} for a in row["assertions"] if a["check"] != "语义复核"
        ],
    )


def translation_review_bundle(es, item):
    """Build strictly isolated per-client bilingual review packets (e.g. TR-25 Web/Android/iOS)."""
    from app.services.eval.eval_service import _clients

    clients = list(_clients(item))
    packets = {}
    seen_proofs: set[str] = set()
    seen_digests: set[str] = set()
    for client in clients:
        pkt = translation_packet(es, item, client)
        if pkt["proof"] in seen_proofs or pkt["evidence_sha256"] in seen_digests:
            raise ValueError("三端复核包未隔离，禁止跨端复用回执")
        seen_proofs.add(pkt["proof"])
        seen_digests.add(pkt["evidence_sha256"])
        packets[client] = pkt
    return {
        "project_id": es.project_id,
        "set_id": es.id,
        "item_id": item.id,
        "batch": es.eval_set_hash,
        "clients": clients,
        "separated_by_client": True,
        "bilingual_adjudication_required": True,
        "packets": packets,
    }
