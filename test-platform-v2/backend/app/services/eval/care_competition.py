"""Isolated, tagged two-seat experiments. Never retry uncertain state changes."""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager

from app.services.eval.care import PORTAL
from app.services.eval.care_archive import owned_history
from app.services.eval.care_chat import queue
from app.services.eval.care_cross import together
from app.services.eval.care_events import count, observe, same, series
from app.services.eval.care_journey import Lab, button, guest, messages, send, settled, body, HAND, issue
from app.services.eval.care_retest import accept
from app.services.eval.care_seats import transfer_button, can_reply


async def tabs(role):
    values = await role.staff.locator("button:visible").evaluate_all(
        r"els=>els.map(e=>e.innerText.trim()).filter(s=>/^(全部|我的|待接待|接待中)\s*\d+$/.test(s))"
    )
    mapping = {re.sub(r"\s*\d+$", "", v): int(re.search(r"\d+$", v)[0]) for v in values}
    return [mapping[k] for k in ("全部", "待接待", "接待中", "我的")] if len(mapping) == 4 else None


async def active(role, tag):
    await role.guard(tag)
    return bool(await button(role.staff, "结束接待").first.is_visible() and await can_reply(role))


async def team(a, b):
    await asyncio.sleep(0.8)
    return await asyncio.gather(tabs(a), tabs(b))


def delta(before, after):
    if not all(before + after):
        return None
    return [v[3] - u[3] for u, v in zip(before, after, strict=True)]


@asynccontextmanager
async def tab(role, *, on_socket=None):
    new = Lab(role.es, {"care": {"scope": {}, "journey": []}, "requested_clients": []}, {})
    new.staff = await asyncio.wait_for(role.staff.context.new_page(), 15)
    new.staff.set_default_timeout(5600)
    new.operator = role.operator
    new.tag = role.tag
    new.opened = role.opened
    try:
        if on_socket is not None:
            new.staff.on("websocket", on_socket)
        await new.staff.goto(PORTAL + "staff/inbox/", wait_until="domcontentloaded")
        await button(new.staff, "退出登录").first.wait_for()
        yield new
    finally:
        await new.staff.close()


async def return_to_inbox(role):
    await role.staff.keyboard.press("Escape")
    await role.staff.goto(PORTAL + "staff/inbox/", wait_until="domcontentloaded")
    await button(role.staff, "退出登录").first.wait_for()
    await asyncio.sleep(0.65)


async def resolve(roles, tag, key):
    """Re-read both owners after an ambiguous reply. Do not click on a guessed winner."""
    candidates = []
    for role in roles:
        role.opened[tag] = key
        try:
            async with asyncio.timeout(16):
                await return_to_inbox(role)
                await role.pick(tag)
                if await active(role, tag):
                    candidates.append(role)
        except Exception:
            continue
    if len(candidates) != 1:
        return None
    owner = candidates[0]
    for role in roles:
        if role is not owner:
            role.opened.pop(tag, None)
    return owner


@asynccontextmanager
async def sessions(lab, a, b):
    pages = []
    try:

        async def connect(role, suffix, wait=False):
            visitor = await guest(lab.browser)
            pages.append(visitor)
            tag = lab.tag + "-" + suffix
            if wait:
                await send(visitor, tag)
                await queue(role, visitor, tag)
            else:
                await accept(role, visitor, tag)
            return visitor, tag, role.opened[tag]

        yield connect
    finally:
        for tag in set(a.opened) | set(b.opened):
            key = a.opened.get(tag) or b.opened.get(tag)
            try:
                owner = await resolve((a, b), tag, key)
                if owner:
                    await owner.end(tag)
                elif await button(a.staff, "接手会话").first.is_visible():
                    await a.guard(tag)
                    await a.take(tag)
                    await a.end(tag)
                    b.opened.pop(tag, None)
            except Exception as exc:
                lab.note(issue(exc))
        if a.opened or b.opened:
            lab.snapshot["unsafe"] = True
        for page in pages:
            await page.context.close()


async def transfer(a, b, tag):
    token = a.opened[tag]
    confirm = await transfer_button(a, a, tag, b.operator)
    await confirm.click()
    await asyncio.sleep(0.85)
    b.opened[tag] = token
    await b.pick(tag)
    if not await active(b, tag):
        raise RuntimeError("transfer ownership unclear")
    a.opened.pop(tag)


async def duplicate(lab, a, b):
    base = await team(a, b)
    async with sessions(lab, a, b) as create, tab(a) as second:
        p, x, _key = await create(a, "same", True)
        await asyncio.gather(a.pick(x), second.pick(x))
        span = await together(*[lambda r=r: button(r.staff, "接手会话").first.click(timeout=1900) for r in [a, second]])
        await asyncio.sleep(0.9)
        msg = x + "-after"
        await send(p, msg)
        after = await team(a, b)
        both = [(await messages(r.panel)).count(msg) for r in [a, second]]
        observe(
            lab,
            "SEAT-01",
            dict(
                同人单席=same(delta(base, after), [1, 0]),
                双页不重=same(both, [1, 1]),
                单接入=count((await body(p)).count("人工客服已接入")),
            ),
            details={"simultaneous": span},
        )
        await a.end(x)


async def round_trip(lab, a, b):
    async with sessions(lab, a, b) as create:
        p, x, key = await create(a, "three")
        series_text = [x + s for s in ("-A1", "-B1", "-A2")]
        start = await team(a, b)
        await a.say(x, series_text[0])
        await transfer(a, b, x)
        middle = await team(a, b)
        await b.say(x, series_text[1])
        await transfer(b, a, x)
        end = await team(a, b)
        await a.say(x, series_text[2])
        rows = await settled(lambda: messages(p), series_text[2])
        await a.end(x)
        closed = await team(a, b)
        hit = await owned_history(a, x, key)
        observe(
            lab,
            "SEAT-06",
            dict(
                三段可追溯=series(hit["words"], series_text) if hit else None,
                无重排=series(rows, series_text),
                无串人=count(sum(lab.tag in v and x not in v for v in rows), 0),
                总数守恒=same(
                    [delta(start, middle), delta(start, end), delta(start, closed)], [[-1, 1], [0, 0], [-1, 0]]
                )
                if all(start + middle + end + closed)
                else None,
            ),
        )


async def race_end(lab, a, b):
    async with sessions(lab, a, b) as create, tab(a) as old:
        p, x, key = await create(a, "resolve")
        await old.pick(x)
        tail = x + "-tail"
        await send(p, tail)
        await old.guard(x)
        commit = await transfer_button(lab, a, x, b.operator)
        ending = button(old.staff, "结束接待").first
        span = await together(lambda: commit.click(timeout=2300), lambda: ending.click(timeout=2300))
        await asyncio.sleep(1)
        owner = await resolve((a, b), x, key)
        handed = owner is b
        if owner:
            await owner.end(x)
        hit = await owned_history(a, x, key)
        if not hit:
            lab.missing("SEAT-05", "无本轮归档，无法裁决结束和转接")
            return
        if not owner and await p.get_by_role("button", name=HAND).first.is_visible():
            a.opened.pop(x, None)
            b.opened.pop(x, None)
        observe(
            lab,
            "SEAT-05",
            dict(
                转接结束可排序=span if handed or not owner else None,
                尾信单轮=count(hit["words"].count(tail)),
                无残留=count(await p.get_by_role("button", name=HAND).count()),
            ),
            details={"transferred": handed, "archived": True},
        )


async def lost_ack(lab, a, b):
    async with sessions(lab, a, b) as create:
        p, x, key = await create(a, "lost")
        before = await team(a, b)
        confirm = await transfer_button(lab, a, x, b.operator)
        hits = []
        pattern = re.compile(r"^https://camel-care-(?:front|back)end-test5\.elelive\.cn/")
        captured = asyncio.Event()
        dropped = asyncio.Event()

        async def lose(route):
            path = route.request.url.split("?", 1)[0].rstrip("/").split("/")[-1]
            if (
                route.request.method not in {"POST", "PATCH", "PUT"}
                or not re.search("transfer|assign|handoff|^status$", path, re.I)
                or captured.is_set()
            ):
                return await route.continue_()
            captured.set()
            try:
                response = await route.fetch(max_retries=0, max_redirects=0, timeout=12000)
                await route.abort("failed")
                hits.append(response.status)
            except Exception as exc:
                lab.note(issue(exc))
                try:
                    await route.abort("failed")
                except Exception as stopped:
                    lab.note(issue(stopped))
            finally:
                dropped.set()

        await a.staff.route(pattern, lose)
        try:
            await asyncio.gather(confirm.click(), send(p, x + "-M1"))
            try:
                await asyncio.wait_for(dropped.wait(), timeout=14)
            except TimeoutError:
                lab.note("未观察到目标转接回执")
            await asyncio.sleep(1.3)
        finally:
            await a.staff.unroute(pattern, lose)
        owner = await resolve((a, b), x, key)
        if not owner or not hits or not 200 <= hits[0] < 300:
            reason = "接手人不唯一" if not owner else "未捕获转接请求"
            if owner and captured.is_set():
                reason = "转接响应未确认成功或未能模拟丢失"
            lab.missing("SEAT-07", reason)
            return
        after = await team(a, b)
        observe(
            lab,
            "SEAT-07",
            dict(
                未知先回查=count(len(hits)),
                来信可找回=count((await messages(owner.panel)).count(x + "-M1")),
                归属计数一致=same(delta(before, after), [-1, 1] if owner is b else [0, 0]),
            ),
            details={"responses": hits},
        )
        await owner.end(x)


async def paired(lab, a, b):
    chosen = set(lab.spec["journey"])
    async with sessions(lab, a, b) as create:
        base = await team(a, b)
        p, x, k = await create(a, "left")
        q, y, j = await create(b, "right")
        before = await team(a, b)
        if "INB-01" in chosen:
            rows = [*before, await tabs(lab)]
            if all(rows):
                observe(
                    lab,
                    "INB-01",
                    dict(
                        三方唯一=same([r[:3] for r in rows], [rows[0][:3]] * 3) if k != j else None,
                        我的为子集=count(sum(r[3] > r[2] for r in rows), 0),
                        未重复相加=same([r[0] for r in rows], [r[1] + r[2] for r in rows]),
                    ),
                    details={"counters": rows},
                )
        if "SEAT-09" in chosen:
            ca, cb = await asyncio.gather(
                transfer_button(lab, a, x, b.operator), transfer_button(lab, b, y, a.operator)
            )
            span = await together(lambda: ca.click(), lambda: cb.click())
            await asyncio.gather(send(p, x + "-X"), send(q, y + "-Y"))
            await asyncio.sleep(1)
            first = await resolve((a, b), x, k)
            second = await resolve((a, b), y, j)
            if not first or not second:
                raise ValueError("cannot reconcile both")
            after = await team(a, b)
            for role, tag in [(first, x), (second, y)]:
                await role.pick(tag)
                await role.say(tag, tag + "-ok")
            incoming = [await messages(v) for v in (p, q)]
            observe(
                lab,
                "SEAT-09",
                dict(
                    交叉无死锁=span,
                    无双归属=count(len(set(a.opened) & set(b.opened)), 0),
                    无串人=same(
                        [
                            incoming[0].count(x + "-ok"),
                            incoming[1].count(y + "-ok"),
                            int(any(y in s for s in incoming[0])),
                            int(any(x in s for s in incoming[1])),
                        ],
                        [1, 1, 0, 0],
                    ),
                    总数守恒=count(sum(delta(base, after)), 2) if delta(base, after) else None,
                ),
            )
            p, q, x, y, k, j = (q, p, y, x, j, k) if first is b and second is a else (p, q, x, y, k, j)
            if x not in a.opened or y not in b.opened:
                return
        await a.pick(x)
        await b.pick(y)
        if "SEAT-10" in chosen:
            start = await team(a, b)
            await asyncio.gather(a.end(x), b.say(y, y + "-B1"))
            await return_to_inbox(a)
            after = await team(a, b)
            archive = await owned_history(a, x, k)
            observe(
                lab,
                "SEAT-10",
                dict(
                    另一人不重排=series(await messages(q), [y, y + "-B1"]),
                    归档隔离=count(sum(y in v for v in archive["words"]), 0) if archive else None,
                    仅本人减一=same(delta(start, after), [-1, 0]),
                ),
            )
        else:
            await a.end(x)
        await b.end(y)


async def repeat(lab, a, b):
    async with sessions(lab, a, b) as create:
        baseline = await team(a, b)
        closed = []
        for i in range(5):
            p, x, key = await create(a, "release-" + str(i))
            await transfer(a, b, x)
            await b.end(x)
            await return_to_inbox(b)
            hit = await owned_history(a, x, key)
            current = await team(a, b)
            closed.append([int(bool(hit)), await p.get_by_role("button", name=HAND).count(), delta(baseline, current)])
            await p.context.close()
        observe(
            lab,
            "SEAT-16",
            dict(
                逐轮归档=same([v[0] for v in closed], [1] * 5),
                无幽灵=same([v[1] for v in closed], [1] * 5),
                计数恢复=same([v[2] for v in closed], [[0, 0]] * 5) if all(v[2] for v in closed) else None,
            ),
        )
