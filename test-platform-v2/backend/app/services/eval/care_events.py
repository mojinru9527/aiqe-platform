"""Minimal, redacted observations. Re-evaluate each comparison on sync, not just at collection."""

from __future__ import annotations

from collections import Counter
from app.services.eval.change_sources import digest
from app.services.eval.care_routes import REPLAY
from app.services.eval.care_scope import WEB


def project(rows, ordered):
    """Use only synthetic markers. Retain duplicate occurrences and ordering, never unrelated messages."""
    positions = {s: i for i, s in enumerate(ordered)}
    if len(positions) != len(ordered) or not positions:
        raise ValueError("ambiguous markers")
    return [positions[s] for s in rows if s in positions]


def series(rows, markers):
    return ["sequence", project(rows, markers), len(markers)]


def same(left, right):
    # For identifiers or text, compare redacted in-run representations.
    return ["same", left, right]


def count(actual, wanted=1):
    return ["count", actual, wanted]


def present(values):
    return ["present", list(values)]


def compare(event):
    if not isinstance(event, list) or not event:
        return None
    match event:
        case ["sequence", list(values), n] if type(n) is int and 0 < n <= 256:
            if all(type(v) is int and 0 <= v < n for v in values):
                return values == list(range(n))
        case ["count", a, b] if type(a) is int and type(b) is int and a >= 0 and b >= 0:
            return a == b
        case ["same", a, b] if type(a) is type(b) and isinstance(a, (list, str)) and a and b:
            return digest(a) == digest(b)
        case ["present", list(values)] if values and all(type(n) is int and n >= 0 for n in values):
            return all(n > 0 for n in values)
        case ["unique", list(values)] if values and all(type(n) is str and n for n in values):
            return len(Counter(values)) == len(values)
        case ["subset", list(small), list(large)] if small and large and all(type(n) is str for n in small + large):
            return set(small) <= set(large)
        case ["overlap", a, b, c, d] if all(type(v) is int and v >= 0 for v in (a, b, c, d)) and b >= a and d >= c:
            return max(a, c) < min(b, d)
    return None


# Independent conditions in catalog order. Numeric constants are fixed counts.
P0 = {
    "ACC-12": [[1, 1, 1], 1, 1],
    "VIS-03": [1, 1, 1],
    "VIS-05": [[1, 0], 1],
    "INB-01": ["same", 0, "same"],
    "INB-06": [[1, 1], [[[0, 1, 2]] * 2, 1], 1],
    "INB-07": [1, 0, 0],
    "INB-09": [0, 0, 0],
    "TPL-02": [1, [0, 1, 1]],
    "CHAT-02": [[1, 1], 1, [1, 0]],
    "CHAT-04": ["seq5", 2, 0],
    "SEAT-01": [[1, 0], [1, 1], 1],
    "SEAT-02": [[1, 0], 1, 1],
    "SEAT-03": ["overlap", [1, 0], 0],
    "SEAT-05": ["overlap", 1, 1],
    "SEAT-06": ["seq3", "seq3", 0, [[-1, 1], [0, 0], [-1, 0]]],
    "SEAT-07": [1, 1, "same"],
    "SEAT-09": ["overlap", 0, [1, 1, 0, 0], 2],
    "SEAT-10": ["seq2", 0, [-1, 0]],
    "SEAT-13": [[[[0, 1, 2]] * 2] * 2, [1, 1], [1, 1], [1, 1]],
    "SEAT-15": ["overlap", 1, [[1, 1]] * 3],
    "HOST-03": [1, 0, 0],
    "MC-08": [1, 0, 0, 0],
    "MC-10": ["seq7", 1, 1],
    "MC-11": [[[0, 1], [0, 1]], 0],
    "MC-15": ["present", [1, 1]],
    "MC-16": [1, "seq2"],
    "MC-18": [1, 0, 1, 1],
    "MC-19": ["overlap", "same"],
    "MC-23": ["seq2", "seq2"],
    "MC-25": [0, 0],
}


ADDITIONAL_RULES = {
    "RBA-07": [[[1], [0]], ["granted", "granted"], 1],
    "LINK-01": [1, 0, 0, 1],
    "LINK-06": [0, 1, 1],
    "HOST-01": [1, 1, 1, 1],
    "HOST-02": [1, 1, [1, 1], [1, 1]],
}
RULES = {**P0, **ADDITIONAL_RULES}


def conforms(event, rule):
    if type(rule) is int:
        return event == count(rule, rule)
    if isinstance(rule, list):
        return digest(event) == digest(same(rule, rule))
    if rule.startswith("seq"):
        return event[0] == "sequence" and event[2] == int(rule[3:])
    return event[0] == rule


def checked(key, device, expected):
    trail = device.get("observations")
    if not isinstance(trail, dict) or not trail or set(trail) != set(expected):
        return False
    if device.get("observation_binding") != digest([device.get("binding"), trail]):
        return False
    if any(compare(e) is not True for e in trail.values()):
        return False
    if key in RULES:
        from app.services.eval.care_contract import MATRIX

        if not all(conforms(trail[k], rule) for k, rule in zip(MATRIX[key].split(), RULES[key], strict=True)):
            return False
    if key in {"MC-08", "INB-07", "HOST-03"}:
        values = device.get("before_after_unread")
        if not (
            isinstance(values, list)
            and len(values) == 2
            and all(type(n) is int and n >= 0 for n in values)
            and values[0] == values[1]
        ):
            return False
        if key == "INB-07":
            avatars = device.get("avatar_counts")
            if "inbox_switch" in device:
                from app.services.eval.care_inbox_switch import isolation

                data = device["inbox_switch"]
                if (
                    not isinstance(data, dict)
                    or isolation(data) is not True
                    or data.get("unread") != values
                    or data.get("avatar_counts") != avatars
                ):
                    return False
                n = 3
            else:
                n = 2 if device.get("binding", {}).get("client") == WEB else 3
            if not (isinstance(avatars, list) and len(avatars) == n and all(type(a) is int and a > 0 for a in avatars)):
                return False
    if key == "LINK-01":
        return device.get("modes") == ["on", "off", "empty"] and device.get("live_match") is True
    if key == "LINK-06":
        return (
            device.get("modes") == ["on", "unavailable", "on"]
            and device.get("live_match") is True
            and device.get("distinct_matches") is True
        )
    if key == "HOST-01":
        return device.get("playing") is True and device.get("distinct_matches") is True
    if key == "HOST-02":
        return device.get("playing") is True and all(
            type(device.get(k)) is int and device[k] > 0 for k in ("failures", "live_frames")
        )
    if key in {"LINK-03", "LINK-04", "HOST-06"}:
        return device.get("playing") is True and device.get("live_match") is True
    if device.get("binding", {}).get("client") not in (None, WEB):
        if key == "MC-25":
            return device.get("explicit_exit") is True
        if key == "MC-10":
            return device.get("logout_before_delivery") is True and device.get("guest_receipt") is True
        if key == "MC-15":
            mech = device.get("offline_mechanism")
            if mech is not None and mech not in ("cdp_page_offline", "webkit_page_offline", "safari_frame_offline"):
                return False
            if device.get("device_network_modified") is True or device.get("ticket_fault_substituted") is True:
                return False
            return all(device.get(k) is True for k in ("page_offline_supported", "offline_verified", "restored_online"))
        if key == "MC-18":
            return (
                device.get("checked_before_member_input") is True
                and device.get("ticket_fault") in ("network_interception", "safari_fetch_abort")
                and digest(device.get("prior_marker_hits")) == digest([0, 0])
            )
    if key == "SEAT-15" and device.get("binding", {}).get("client") != WEB:
        return (
            device.get("member_bound") is True
            and device.get("roles") == 2
            and (digest(device.get("deliveries")) == digest([[1, 1]] * 3))
        )
    if key == "HOST-03" and device.get("binding", {}).get("client") != WEB:
        return device.get("prior_tab_bound") is True and device.get("owner_copies") == 1
    if key == "RBA-07":
        return (
            device.get("transferred") is True
            and device.get("prior_denied") is True
            and device.get("sound_states") == [[1], [0]]
            and device.get("permissions") == [["denied"] * 2, ["granted"] * 2]
        )
    if key == "PWD-03":
        return (
            device.get("client_only") is True
            and type(device.get("offline_requests")) is int
            and device["offline_requests"] == 0
            and device.get("matching_field") is True
            and device.get("correction") is True
        )
    if key == "CHAT-05" and "matched_old_round" in device:
        return device["matched_old_round"] is True and digest(
            [device.get("owner_action"), device.get("peer_action")]
        ) == digest([1, 0])
    if key == "INB-08" and "first_visible" in device:
        return (
            device.get("confirmed_response") is True
            and device.get("collapsed") is True
            and (device["first_visible"] is True or device.get("retry") is True)
        )
    if key == "NTF-03":
        changes = device.get("presence_changes")
        if changes is not None and not (
            isinstance(changes, list) and changes and digest(changes[-1]) == digest([device.get("offline_ms"), [1, 0]])
        ):
            return False
        return (
            device.get("counts") == [[1, 1]] * 4
            and type(device.get("offline_ms")) is int
            and (device["offline_ms"] > 0 and trail["离线延迟"] == present([device["offline_ms"]]))
        )
    if key == "NTF-02":
        return device.get("bound_notice") is True and device.get("transfer_confirmed") is True
    if key == "SEAT-17":
        return device.get("distinct_visitors") is True and device.get("delivered_offline") is False
    if key == "LINK-02":
        return all(
            type(device.get(k)) is int and device[k] == value
            for k, value in (("before", 0), ("peak", 1), ("active", 1))
        ) and (type(device.get("live_frames")) is int and device["live_frames"] > 0)
    if key in {"SEAT-01", "SEAT-02"}:
        simultaneous = device.get("simultaneous")
        return compare(simultaneous) is True and simultaneous[0] == "overlap"
    if key in {"TPL-01", "TPL-02"}:
        return device.get("template_distinct") is True
    if key == "TPL-03":
        return device.get("template_menu_ready") is True
    if key == "VIS-05":
        return device.get("offline") is True and device.get("stale") is True
    if key == "SEAT-07":
        return trail["归属计数一致"][2] in ([-1, 1], [0, 0])
    if key == "INB-01":
        rows = device.get("counters")
        if (
            not isinstance(rows, list)
            or len(rows) != 3
            or not all(
                isinstance(r, list)
                and len(r) == 4
                and all(type(v) is int and v >= 0 for v in r)
                and r[0] == r[1] + r[2]
                and r[3] <= r[2]
                and r[2] >= 2
                for r in rows
            )
        ):
            return False
        return (
            rows[0][:3] == rows[1][:3] == rows[2][:3]
            and trail["三方唯一"] == same([r[:3] for r in rows], [rows[0][:3]] * 3)
            and trail["未重复相加"] == same([r[0] for r in rows], [r[1] + r[2] for r in rows])
        )
    if key == "MC-19":
        from app.services.eval.care_race import verified

        trials = device.get("trials")
        if trials is not None:
            return isinstance(trials, list) and verified(device, len(trials))
        # Legacy V8 batches did not request repeated trials. Their original
        # single-round transcript is still independently checked.
        order = device.get("order")
        if not isinstance(order, dict) or set(order) != {"pc", "peer", "staff"}:
            return False
        desk = order["staff"]
        return (
            desk in ([0, 1, 2], [1, 0, 2])
            and all(digest(v) == digest(desk) for v in order.values())
            and trail["三方顺序一致"][1][:2] == [desk, desk]
        )
    return True


def observe(lab, key, events, *, client=WEB, details=None, reason="", category="CAPABILITY_GAP"):
    from app.services.eval.care_contract import binding, CHECKS

    if key not in lab.spec["journey"]:
        return
    if key not in REPLAY or events.keys() - CHECKS[key].keys():
        raise ValueError("unbound observations")
    facts = {name: compare(events.get(name)) for name in CHECKS[key]}
    for name, event in events.items():
        if event and event[0] == "overlap" and facts[name] is False:
            # The driver missed the race window. This is not a product defect.
            facts[name] = None
            reason = "未捕获动作重叠时间，需重新调度"
    bound = binding(key, client, lab.tag, lab.snapshot["batch"])
    data = {**(details or {}), "observations": events, "observation_binding": digest([bound, events])}
    missing = [n for n, v in facts.items() if v is None]
    if missing:
        reason = (reason + " 缺少独立观测 " + "、".join(missing)).strip()
    lab.record(key, client=client, details=data, reason=reason, **facts)
    row = lab.rows.get((key, client))
    if row and row["outcome"] == "BLOCKED":
        row["gap"] = category
