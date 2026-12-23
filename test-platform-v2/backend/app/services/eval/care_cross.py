"""Member recovery and cross-context tests, bounded to the two project fixtures."""

import asyncio
import time

from app.services.eval.care_events import count, observe, project, same, series
from app.services.eval.care_journey import body, button, field, messages, send, settled
from app.services.eval.care_members import ENTRY, HOME, frame, identity, login, open_chat
from app.services.eval.care_archive import owned_history
from app.services.eval.care_readouts import PENDING_LABELS, UNREAD, select_pair


async def together(*actions):
    gate = asyncio.Event()

    async def run(action):
        await gate.wait()
        start = time.perf_counter_ns()
        await action()
        return start, time.perf_counter_ns()

    tasks = [asyncio.create_task(run(a)) for a in actions]
    gate.set()
    times = await asyncio.gather(*tasks, return_exceptions=True)
    for item in times:
        if isinstance(item, BaseException):
            raise item
    return ["overlap", *times[0], *times[1]]


async def open_peer_chat(page):
    """Recover an empty new document only. Never reload a suspended old page."""
    from app.services.eval.care_members import SupportEntryUnavailable

    try:
        return await open_chat(page)
    except SupportEntryUnavailable:
        if (
            page.url != ENTRY
            or await page.locator("iframe,textarea,input,article,[contenteditable=true],dialog,[role=dialog]").count()
        ):
            raise
        await page.reload(wait_until="domcontentloaded")
        return await open_chat(page)


async def peer(lab, account, width=390):
    ctx = await lab.browser.new_context(viewport={"width": 1380, "height": 870})
    ctx.set_default_timeout(9500)
    try:
        home = await ctx.new_page()
        await home.goto(HOME + "/q/news", wait_until="domcontentloaded")
        await login(home, account)
        page = home
        await page.set_viewport_size({"width": width, "height": 844})
        await page.goto(ENTRY, wait_until="domcontentloaded")
        return ctx, await open_peer_chat(page)
    except BaseException:
        await ctx.close()
        raise


async def simultaneous(lab, account):
    from app.services.eval.care_journey import HAND

    ctx, f = await peer(lab, account, 1380)
    tag = lab.tag + "-parallel"
    try:
        if not await f.get_by_role("button", name=HAND).first.is_visible() or await field(f).input_value():
            lab.missing("MC-19", "主体非空闲，保留原接待", "BLOCKED_RESOURCE")
            return
        # The member widget hides the anonymous visitor prefix. Bind to a unique
        # message and verify the selected panel before accepting the handoff.
        await send(f, tag)
        if tag not in (await settled(lambda: messages(f), tag) or []):
            raise ValueError("missing member marker")
        lab.opened[tag] = ""
        await f.get_by_role("button", name=HAND).first.click()
        await asyncio.sleep(0.7)
        await lab.pick(tag)
        await lab.take(tag)
        if not (await identity(lab))["logged"]:
            raise ValueError("not a member")
        await parallel(lab, tag, f, account)
    finally:
        if tag in lab.opened:
            await lab.finish_guests()
        await ctx.close()


async def parallel(lab, tag, f, account):
    ctx, second = await peer(lab, account)
    try:
        f = await open_chat(f.page)
        if tag not in await messages(second) or tag not in await messages(f):
            raise ValueError("unbound session")
        from app.services.eval.care_race import collect
        from app.services.eval.care_scope import WEB

        async def prepare(marks):
            if await field(f).input_value() or await field(second).input_value():
                raise ValueError("existing draft")
            await asyncio.gather(field(f).fill(marks[0]), field(second).fill(marks[1]))

        async def desk(marks):
            return project(await messages(lab.panel), marks)

        async def read(marks):
            return dict(
                staff=await desk(marks),
                pc=project(await messages(f), marks),
                peer=project(await messages(second), marks),
            )

        await collect(
            lab,
            tag,
            WEB,
            prepare,
            lambda _: field(f).press("Enter"),
            lambda _: field(second).press("Enter"),
            desk,
            read,
            lambda m: lab.say(tag, m),
            {"peer": "mobile_viewport", "real_device": False},
        )
    finally:
        await ctx.close()


async def offline(lab, tag, f):
    ctx = f.page.context
    value = tag + "-Q15"
    box = field(f)
    await box.fill(value)
    try:
        await ctx.set_offline(True)
        await asyncio.sleep(0.8)
        if not await f.evaluate("navigator.onLine === false"):
            raise ValueError("offline not confirmed")
        await box.press("Enter")
        await asyncio.sleep(0.9)
        flags = await f.evaluate(PENDING_LABELS)
        draft = await box.input_value()
    finally:
        await ctx.set_offline(False)
    if not await f.evaluate("navigator.onLine === true"):
        raise ValueError("online not confirmed")
    await asyncio.sleep(2.5)
    f = await open_chat(f.page)
    rows = await settled(lambda: messages(lab.panel), value)
    own = await messages(f)
    observe(
        lab,
        "MC-15",
        dict(
            待发可辨=["present", [flags + int(draft == value)]],
            恢复一次=same([rows.count(value), own.count(value)], [1, 1]),
        ),
        details={"labels": flags, "draft": draft == value},
    )


async def ticket(lab, tag, page):
    from app.services.eval.care_host_checks import close, offline_retry

    await close(page)
    hits = []

    async def drop(route):
        hits.append(1)
        await route.abort("failed")

    pat = HOME + "/api/camel-care/ticket*"
    await page.route(pat, drop, times=1)
    try:
        await button(page, "Online support").first.click()
        retry = await offline_retry(page)
        stale = tag in await body(page) or bool(frame(page) and tag in await body(frame(page)))
    finally:
        await page.unroute(pat, drop)
    if not hits:
        lab.missing("MC-18", "未命中本页取票请求")
        return
    if retry:
        await retry.click()
    f = await open_chat(page)
    observe(
        lab,
        "MC-18",
        dict(
            取票失败=count(len(hits)),
            无旧号=count(int(stale), 0),
            可重试=count(int(bool(retry) and await field(f).is_editable())),
            单会话=count(len([c for c in page.frames if c.url.startswith(f.url.split("?")[0])])),
        ),
    )


async def archive_member(lab, tag, seq):
    hit = await owned_history(
        lab, seq[0], operator=lab.operator, authored=[(seq[2], lab.operator), (seq[4], lab.operator)]
    )
    if not hit:
        lab.missing("CHAT-04", "缺少会员归档与本轮标记关联")
        return
    rows = hit["words"]
    observe(
        lab,
        "CHAT-04",
        dict(
            合并后单轮=series(rows, seq),
            作者归属=count(sum(hit["authors"]), 2),
            无他人消息=count(sum(lab.tag + "-N" in v for v in rows), 0),
        ),
    )


async def sign_in_after_guest(page, chat, marker, account):
    # Keep the new visitor's cookie jar, without keeping an extra renderer
    # alongside the suspended tab, original member, and operator.
    rows = await settled(lambda: messages(chat), marker)
    if (rows or []).count(marker) != 1 or await field(chat).input_value() or page.url != ENTRY:
        raise ValueError("new guest not acknowledged or draft pending")
    await page.goto(HOME + "/q/news", wait_until="domcontentloaded")
    await page.set_viewport_size({"width": 1380, "height": 870})
    await login(page, account)
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(ENTRY, wait_until="domcontentloaded")


async def merge(lab, tag, seq, account):
    ctx = await lab.browser.new_context(viewport={"width": 1380, "height": 870})
    ctx.set_default_timeout(9000)
    try:
        other = await asyncio.wait_for(ctx.new_page(), 15)
        await other.set_viewport_size({"width": 390, "height": 844})
        await other.goto(ENTRY, wait_until="domcontentloaded")
        f = await open_chat(other)
        fresh = tag + "-g3"
        late = tag + "-offline"
        await lab.say(tag, late)
        await send(f, fresh)
        await sign_in_after_guest(other, f, fresh, account)
        f = await open_chat(other)
        rows = await settled(lambda: messages(f), late)
        who = await identity(lab)
        await lab.guard(tag)
        observe(
            lab,
            "MC-10",
            dict(
                七条有序=series(rows, [*seq, late, fresh]),
                原人接待=count(int(who["owner"] and who["logged"])),
                离线恢复=count(rows.count(late)),
            ),
            details={"peer": "mobile_viewport", "real_device": False, "same_tab_login": True},
        )
    finally:
        await ctx.close()


async def surface(f, page, tag):
    text = await body(page)
    content = await body(f)
    summary = await f.locator("[class*=summary],[class*=preview],input").all_text_contents()
    unread = await f.locator("body").evaluate(UNREAD)
    return dict(
        body=content.count(tag),
        summary=(text + "".join(summary) + await field(f).input_value()).count(tag),
        unread=unread,
    )


async def switched(lab, tag, page, f, other, account, stale=None):
    if (await messages(f)).count(other) != 1:
        raise ValueError("switched account baseline missing")
    base = await surface(f, page, tag)
    late = tag + "-late"
    desk = None
    from app.services.eval.care_inbox_switch import exchange, isolation, isolation_count

    if "INB-07" in lab.spec["journey"]:
        from app.services.eval.care_chat import queue
        from app.services.eval.care_journey import HAND

        hand = f.get_by_role("button", name=HAND)
        if (
            await hand.count() == 1
            and await hand.is_visible()
            and not await field(f).input_value()
            and not base["body"]
            and not base["summary"]
        ):
            await queue(lab, f, other)
            desk = await exchange(lab, tag, other, late, f.evaluate)
    if desk is None:
        await lab.say(tag, late)
    await asyncio.sleep(1.2)
    after = await surface(f, page, tag)
    unread = select_pair([base["unread"], after["unread"]], desk)
    evidence = {
        "before_after_unread": unread,
        "client_control": (desk or {}).get("client_control"),
        "counter_probe": (desk or {}).get("counter_probe"),
    }
    if "MC-08" in lab.spec["journey"]:
        observe(
            lab,
            "MC-08",
            dict(
                本人可见=count((await messages(f)).count(other)),
                无旧正文=count(base["body"] + after["body"], 0),
                无旧摘要草稿=count(base["summary"] + after["summary"], 0),
                无旧未读=count(abs(unread[1] - unread[0]), 0) if None not in unread else None,
            ),
            details=evidence,
        )

    async def inbox():
        if (await messages(f)).count(other) != 1:
            raise ValueError("switched account marker missing")
        ctx, a = await peer(lab, account)
        try:
            verdict = isolation(desk)
            evidence = {"inbox_switch": desk, "owner_probe": True}
            if desk:
                evidence.update(before_after_unread=desk["unread"], avatar_counts=desk["avatar_counts"])
            observe(
                lab,
                "INB-07",
                dict(
                    迟到回复归原人=count((await settled(lambda: messages(a), late)).count(late)),
                    换号无正文=count(base["body"] + after["body"], 0),
                    无草稿摘要头像=isolation_count(base["summary"] + after["summary"], verdict),
                ),
                details=evidence,
            )
        finally:
            await ctx.close()

    if "INB-07" in lab.spec["journey"]:
        await lab.attempt("INB-07", inbox)
    if stale:

        async def previous():
            await stale.bring_to_front()
            await asyncio.sleep(0.8)
            old = frame(stale)
            prior = await surface(old, stale, tag) if old and await field(old).is_visible() else None
            if prior and (prior["body"] or prior["summary"]):
                observe(
                    lab,
                    "HOST-03",
                    dict(
                        旧页校验=count(0),
                        迟到隔离=count(prior["body"], 0) if prior["body"] else None,
                        摘要草稿隔离=count(prior["summary"], 0) if prior["summary"] else None,
                    ),
                    details={**evidence, "initial_old_marker": True},
                    reason="切换后旧页首次可见时仍包含本轮原会员标记",
                )
                return
            active = await open_chat(stale)
            visible = await surface(active, stale, tag)
            observe(
                lab,
                "HOST-03",
                dict(
                    旧页校验=count(int(other in await body(active))),
                    迟到隔离=count(visible["body"] + base["body"] + after["body"], 0),
                    摘要草稿隔离=isolation_count(
                        visible["summary"] + base["summary"] + after["summary"],
                        unread[0] == unread[1] if None not in unread else None,
                    ),
                ),
                details=evidence,
            )

        await lab.attempt("HOST-03", previous)
        await stale.close()


async def go_back(lab, tag, page):
    await page.goto(HOME + "/q/news", wait_until="domcontentloaded")
    await page.go_back(wait_until="domcontentloaded")
    if not page.url.startswith(ENTRY):
        raise ValueError("history target")
    await asyncio.sleep(0.6)
    old = frame(page)
    first = (await body(page)).count(tag)
    if old:
        first += (await body(old)).count(tag)
    s = await surface(await open_chat(page), page, tag)
    observe(lab, "MC-25", dict(返回无泄露=count(first, 0), 重开无泄露=count(s["body"] + s["summary"], 0)))
