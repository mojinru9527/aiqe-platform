"""Reduce the immutable journey log. Only observed envelopes may be relearned."""

import re
from collections import defaultdict

from sqlalchemy import or_, select

from app.models.qa_governance import QaKnowledgeFeedbackLog as Signal
from app.qa_agent.business.live_logs import match
from app.qa_agent.pack_loader import stable_digest


def compatible(previous, observed):
    # A holder may move. Changing a type, parameter, field or assertion needs review.
    def signature(s):
        return re.sub(r" · (data|detail|items) · ", " · ", s, count=1)

    return (
        bool(previous)
        and len(previous) == len(observed)
        and all(signature(x) == signature(y) for x, y in zip(previous, observed, strict=True))
    )


def reduce_history(events):
    active = []
    sample = []
    pending = []
    revision = 0
    last_fault = None
    count = clean = 0
    suspended = False
    recovery = False
    for event in events:
        ok = event["status"] == "PASS"
        fault = event.get("fault")
        if not ok and fault:
            same = last_fault and (fault["route"], fault["code"]) == (last_fault["route"], last_fault["code"])
            count = count + 1 if same else 1
            clean = 0
            last_fault = fault
            recovery = recovery or count >= 2
        elif ok:
            clean += 1
            count = 0
            if clean >= 2:
                recovery = False
        else:
            count = clean = 0
        patterns = event.get("patterns")
        if active and event.get("envelope_drift") and not ok:
            suspended = True
            pending = []
        elif suspended:
            check = event.get("recheck")
            if not check or event["status"] != "BLOCKED" or not compatible(active, check):
                pending = []
            elif pending == check:
                revision += int(active != check)
                active = check
                pending = []
                suspended = False
            else:
                pending = check
        elif ok and patterns:
            if patterns == sample and not active:
                active = patterns
            sample = patterns
        else:
            sample = []
    return dict(
        patterns=[] if suspended else active,
        previous=active if suspended else [],
        pending=pending,
        revision=revision,
        recovery=recovery,
        consecutive=count,
        latest=last_fault,
    )


def scope_key(grant):
    return stable_digest(
        [
            grant.project_id,
            grant.pack_slug,
            grant.version_id,
            grant.environment,
            grant.model_dump(exclude={"discovery"}),
            grant.discovery.reads,
        ]
    )


def insights(db, scope, grant, read_scope):
    groups = defaultdict(list)
    query = (
        select(Signal.payload_json)
        .filter_by(project_id=scope.project_id, version_id=scope.version_id, item_type="journey")
        # A pre-upgrade successful read may be the evidence a later drift suspended.
        .where(
            or_(
                Signal.payload_json["feedback_scope"].as_string() == scope_key(grant),
                Signal.payload_json["read_scope"].as_string() == read_scope,
            )
        )
        .order_by(Signal.applied_at.desc(), Signal.id.desc())
        .limit(300)
    )
    for event in db.scalars(query):
        groups[event["relation"]].append(event)
    out = []
    for rows in list(groups.values())[:30]:
        state = reduce_history(reversed(rows))
        fault = state["latest"]
        if not (fault or state["previous"] or state["revision"]):
            continue
        out.append(
            dict(
                label=rows[0]["label"],
                revision=state["revision"],
                suspended=bool(state["previous"]),
                recovery=state["recovery"],
                repeat=state["consecutive"],
                code=fault["code"] if fault else None,
                errors=match(grant, fault) if fault else [],
            )
        )
    return out
