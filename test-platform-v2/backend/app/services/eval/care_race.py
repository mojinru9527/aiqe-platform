"""Bounded, single-send MC-19 trials. Only marker positions leave the clients."""

import asyncio
import time

from app.services.eval.care_events import compare, observe, same
from app.services.eval.change_sources import digest

MODES = ("parallel", "pc_first", "peer_first")
ROLES = {"pc", "peer", "staff"}


def expected_order(trial):
    mode = trial["mode"]
    reverse = mode == "peer_first" or (mode == "parallel" and trial["order"]["staff"] == [1, 0, 2])
    return [[1, 0, 2] if reverse else [0, 1, 2]] * 3


def valid_order(order, mode):
    if not isinstance(order, dict) or set(order) != ROLES:
        return False
    allowed = [[0, 1, 2], [1, 0, 2]]
    if mode != "parallel":
        allowed = [allowed[int(mode == "peer_first")]]
    return any(all(digest(v) == digest(expected) for v in order.values()) for expected in allowed)


def valid_span(span, mode):
    if not isinstance(span, list) or len(span) != 5 or span[0] != "overlap" or compare(span) is None:
        return False
    _, a, b, c, d = span
    if min(b - a, d - c) <= 0:
        return False
    return compare(span) if mode == "parallel" else (b <= c if mode == "pc_first" else d <= a)


def verified(device, required):
    trials = device.get("trials")
    if not isinstance(trials, list) or required not in (1, 3) or len(trials) != required:
        return False
    if device.get("trial_digest") != digest([device.get("binding"), trials]):
        return False
    tag = device.get("conversation")
    if not isinstance(tag, str) or not tag.startswith(str(device.get("run")) + "-"):
        return False
    end = -1
    for trial, mode in zip(trials, MODES[:required], strict=True):
        if not isinstance(trial, dict) or trial.get("mode") != mode or not valid_span(trial.get("span"), mode):
            return False
        span = trial["span"]
        if min(span[1], span[3]) <= end or not valid_order(trial.get("order"), mode):
            return False
        if trial.get("markers") != digest(tokens(device.get("conversation", ""), mode)):
            return False
        if trial.get("stable") != 3:
            return False
        end = max(span[2], span[4])
    return (
        bool(device.get("conversation"))
        and device.get("order") == trials[0]["order"]
        and (
            device.get("observations", {}).get("三方顺序一致")
            == same([expected_order(t) for t in trials], [expected_order(t) for t in trials])
            and device.get("observations", {}).get("双端并发") == trials[0]["span"]
        )
    )


def tokens(tag, mode):
    return [f"{tag}-{mode}-{part}" for part in ("left", "right", "ack")]


async def converge(read, ready, limit=14):
    previous = None
    stable = 0
    for attempt in range(limit):
        if attempt:
            await asyncio.sleep(0.35)
        value = await read()
        stable = (stable + 1 if previous == value else 1) if ready(value) else 0
        if stable >= 3:
            break
        previous = value
    return value, stable


async def collect(lab, tag, client, prepare, left, right, desk, read, ack, details):
    from app.services.eval.care_contract import binding
    from app.services.eval.care_cross import together

    trials = []
    reason = ""
    incomplete = False
    modes = MODES if lab.scope.get("race_repeats") else MODES[:1]
    for mode in modes:
        marks = tokens(tag, mode)
        if any((await read(marks)).values()):
            raise ValueError("reused markers")
        await prepare(marks)
        if mode == "parallel":
            span = await together(lambda marks=marks: left(marks[0]), lambda marks=marks: right(marks[1]))
        else:
            spans = {}
            for i in [0, 1] if mode == "pc_first" else [1, 0]:
                start = time.perf_counter_ns()
                await (left, right)[i](marks[i])
                spans[i] = [start, time.perf_counter_ns()]
                if len(spans) == 1:
                    seen, stable = await converge(lambda marks=marks: desk(marks), lambda v, i=i: v == [i])
                    if stable != 3 or seen != [i]:
                        raise ValueError("unconfirmed first send")
            span = ["overlap", *spans[0], *spans[1]]
        seen, stable = await converge(lambda marks=marks: desk(marks), lambda v: sorted(v) == [0, 1])
        if stable == 3:
            await ack(marks[2])
        order, stable = await converge(lambda marks=marks: read(marks), lambda o: all(2 in v for v in o.values()))
        trials.append(dict(mode=mode, markers=digest(marks), span=span, order=order, stable=stable))
        if not valid_span(span, mode) or stable != 3:
            incomplete = True
            reason = "未捕获指定时序或稳定的三方回执，停止后续发送"
            break
        if not valid_order(order, mode):
            reason = "已稳定观察到顺序冲突或重复回执"
            break
    first = trials[0]
    bound = binding("MC-19", client, lab.tag, lab.snapshot["batch"])
    actual = [[t["order"][k] for k in ("pc", "peer", "staff")] for t in trials]
    expected = [expected_order(t) for t in trials]
    observe(
        lab,
        "MC-19",
        {"双端并发": first["span"], "三方顺序一致": None if incomplete else same(actual, expected)},
        client=client,
        reason=reason,
        details={
            **details,
            "conversation": tag,
            "order": first["order"],
            "trials": trials,
            "trial_digest": digest([bound, trials]),
        },
    )
