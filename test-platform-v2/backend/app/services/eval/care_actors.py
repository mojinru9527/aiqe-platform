"""Two independent seats and a third read-only observer for the scoped test project."""

from __future__ import annotations

import asyncio
import re

from app.services.eval.care import PORTAL
from app.services.eval.care_archive import owned_history
from app.services.eval.care_competition import (
    active,
    delta,
    duplicate,
    lost_ack,
    paired,
    race_end,
    repeat,
    resolve,
    return_to_inbox,
    round_trip,
    sessions,
    team,
)
from app.services.eval.care_cross import open_peer_chat, together
from app.services.eval.care_events import count, observe, same, series
from app.services.eval.care_journey import button, field, guest, body, send, prefix, messages, HAND
from app.services.eval.care_members import ENTRY, HOME, fixtures, identity, login, open_chat
from app.services.eval.care_retest import DIALOG, accept
from app.services.eval.care_seats import can_reply, transfer_button


async def changing(lab, a, b):
    accounts = fixtures(lab.es.project_id)
    if not accounts:
        lab.missing("SEAT-13 INB-06", "缺少专用测试会员", "BLOCKED_RESOURCE")
        return
    evidence = []
    async with sessions(lab, a, b):
        for i in (0, 1):
            ctx = await lab.browser.new_context(viewport={"width": 1380, "height": 860})
            ctx.set_default_timeout(9500)
            try:
                x = lab.tag + "-upgrade" + str(i)
                home, page = await ctx.new_page(), await ctx.new_page()
                await home.goto(HOME + "/q/news", wait_until="domcontentloaded")
                await page.goto(ENTRY, wait_until="domcontentloaded")
                f = await open_chat(page)
                await send(f, x)
                a.opened[x] = ""
                await f.get_by_role("button", name=HAND).first.click()
                await asyncio.sleep(1)
                await a.pick(x)
                if i:
                    await a.take(x)
                before = await team(a, b)
                await login(home, accounts[0])
                f = await open_chat(page)
                await a.guard(x)
                after = await team(a, b)
                if not i:
                    await a.take(x)
                await send(f, x + "-M2")
                await a.say(x, x + "-A")
                who = await identity(a)
                b.opened[x] = ""
                try:
                    await b.pick(x)
                    read_only = not await can_reply(b) and not await button(b.staff, "接手会话").first.is_visible()
                finally:
                    b.opened.pop(x, None)
                seq = [x, x + "-M2", x + "-A"]
                stable = int(bool(all(before + after)) and before == after)
                evidence.append(
                    [
                        series(await messages(f), seq)[1],
                        series(await messages(a.panel), seq)[1],
                        int(who["logged"] and who["owner"]),
                        int(read_only),
                        stable if all(before + after) else None,
                    ]
                )
                await a.end(x)
            finally:
                await ctx.close()
    observed = [entry[0:2] for entry in evidence]
    owners = [entry[2] for entry in evidence]
    blocked = [entry[3] for entry in evidence]
    totals = [entry[4] for entry in evidence]
    observe(
        lab,
        "SEAT-13",
        dict(
            两态合并=same(observed, [[[0, 1, 2]] * 2] * 2),
            原人不变=same(owners, [1, 1]),
            不可再抢=same(blocked, [1, 1]),
            总数守恒=same(totals, [1, 1]) if None not in totals else None,
        ),
    )
    observe(
        lab,
        "INB-06",
        dict(
            升级唯一=same(totals, [1, 1]) if None not in totals else None,
            原人续聊=same([observed[1], owners[1]], [[[0, 1, 2]] * 2, 1]),
            乙无权=count(blocked[1]),
        ),
    )


async def bind_peer(first, other, tag):
    """Observe one acknowledged marker before opening the second member window."""
    from app.services.eval.care_journey import settled, field

    async def idle(frame):
        hand = frame.get_by_role("button", name=HAND)
        return await hand.count() == 1 and await hand.is_visible() and not await field(frame).input_value()

    if not await idle(first):
        return None
    await send(first, tag)
    if (await settled(lambda: messages(first), tag) or []).count(tag) != 1:
        return None
    page = await other.new_page()
    page.set_default_timeout(9500)
    await page.goto(ENTRY, wait_until="domcontentloaded")
    second = await open_peer_chat(page)
    if (await settled(lambda: messages(second), tag) or []).count(tag) != 1:
        return None
    for view in (first, second):
        if not await idle(view) or (await messages(view)).count(tag) != 1:
            return None
    return second


async def concurrent_member(lab, a, b):
    accounts = fixtures(lab.es.project_id)
    if not accounts:
        lab.missing("SEAT-15", "缺少专用测试会员", "BLOCKED_RESOURCE")
        return
    async with sessions(lab, a, b):
        ctx = await lab.browser.new_context(viewport={"width": 1380, "height": 860})
        ctx.set_default_timeout(9500)
        other = None
        try:
            home = await ctx.new_page()
            await home.goto(HOME + "/q/news", wait_until="domcontentloaded")
            await login(home, accounts[0])
            other = await lab.browser.new_context(
                storage_state=await ctx.storage_state(), viewport={"width": 390, "height": 844}
            )
            await home.goto(ENTRY, wait_until="domcontentloaded")
            first = await open_peer_chat(home)
            x = lab.tag + "-dual"
            second = await bind_peer(first, other, x)
            if second is None:
                lab.missing("SEAT-15", "两端未绑定唯一标记或不是空闲状态，未发起双端申请", "NEEDS_REVIEW")
                return
            hand = [f.get_by_role("button", name=HAND).first for f in (first, second)]
            a.opened[x] = ""
            span = await together(*(lambda c=c: c.click(timeout=2500) for c in hand))
            await asyncio.sleep(1)
            await a.pick(x)
            await a.take(x)
            await asyncio.gather(send(first, x + "-X"), send(second, x + "-Y"))
            b.opened[x] = ""
            try:
                await b.pick(x)
                alone = await active(a, x) and not await can_reply(b)
            finally:
                b.opened.pop(x, None)
            seq = [x + "-X", x + "-Y"]
            from app.services.eval.care_race import converge

            async def receipts():
                return [[r for r in await messages(f) if r in seq] for f in (first, second, a.panel)]

            rows, stable = await converge(receipts, lambda rows: all(set(seq) <= set(r) for r in rows))
            observe(
                lab,
                "SEAT-15",
                dict(
                    双端申请=span,
                    单处理人=count(int(alone)),
                    消息可追溯=same([[r.count(t) for t in seq] for r in rows], [[1, 1]] * 3) if stable == 3 else None,
                ),
                details={"independent_contexts": 2, "real_device": False},
            )
            await a.end(x)
        finally:
            if other:
                await other.close()
            await ctx.close()


async def proactive(lab, a, b, case):
    """Act only on a new guest's exact API token. Never use a list index."""
    async with sessions(lab, a, b):
        p = await lab.browser.new_page(locale="zh-CN")
        p.set_default_timeout(7000)
        try:
            async with p.expect_response(lambda v: v.url.split("?")[0] == PORTAL + "api/chat") as response:
                await p.goto(PORTAL, wait_until="domcontentloaded")
            key = (await (await response.value).json()).get("conversation_id", "")[:8]
            if not re.fullmatch("[a-zA-Z0-9-]{8}", key):
                raise ValueError("missing guest reference")
            x = lab.tag + "-" + case

            async def draft(role, value):
                await role.staff.goto(PORTAL + "staff/visitors/", wait_until="domcontentloaded")
                row = role.staff.locator("tbody tr").filter(has_text=key)
                await row.get_by_text("发起聊天", exact=True).click()
                dlg = role.staff.locator(DIALOG).first
                await field(dlg).fill(value)
                if await row.count() != 1 or await field(dlg).input_value() != value:
                    raise ValueError("guest changed")
                return button(dlg, "发送并接待").first

            ca = await draft(a, x + "-A")
            if case == "VIS-03":
                await a.staff.keyboard.press("Escape")
                cancelled = await p.get_by_role("button", name=HAND).count()
                ca = await draft(a, x + "-A")
                a.opened[x] = key
                await ca.click()
            else:
                cb = await draft(b, x + "-B")
                a.opened[x] = b.opened[x] = key
                if case == "VIS-05":
                    await cb.click()
                    await asyncio.sleep(0.9)
                    await p.context.set_offline(True)
                    try:
                        disconnected = await p.evaluate("navigator.onLine===false")
                        await asyncio.sleep(1.2)
                        stale = await ca.is_visible() and await ca.is_enabled()
                        if stale and disconnected:
                            await ca.click(timeout=2300)
                    finally:
                        await p.context.set_offline(False)
                    await p.reload(wait_until="domcontentloaded")
                    await field(p).wait_for()
                else:
                    span = await together(lambda: ca.click(timeout=2500), lambda: cb.click(timeout=2500))
            await asyncio.sleep(1.4)
            words = await messages(p)
            owner = await resolve((a, b), x, key)
            if not owner:
                raise ValueError("ambiguous owner")
            winner = x + ("-A" if owner is a else "-B")
            loser = x + ("-B" if owner is a else "-A")
            other = b if owner is a else a
            await other.guard(x)
            exclusive = not await can_reply(other)
            if case == "VIS-03":
                observe(
                    lab,
                    case,
                    dict(
                        取消不建=count(cancelled),
                        首条一次=count(words.count(winner)),
                        甲接待乙同步=count(int(owner is a and exclusive)),
                    ),
                )
            elif case == "VIS-05":
                observe(
                    lab,
                    case,
                    dict(
                        离线不误发=same([words.count(x + "-B"), words.count(x + "-A")], [1, 0]),
                        无双归属=count(int(exclusive)) if disconnected and stale else None,
                    ),
                    details={"offline": disconnected, "stale": stale},
                )
            else:
                observe(
                    lab,
                    case,
                    dict(
                        首条未误投=same([words.count(winner), words.count(loser)], [1, 0]),
                        单归属=count(int(exclusive)),
                        败方可恢复=count(
                            int(
                                await button(other.staff, "退出登录").first.is_visible()
                                and x in await other.panel.inner_text()
                            )
                        ),
                    ),
                    details={"simultaneous": span},
                )
            await owner.end(x)
        finally:
            await p.context.close()


async def collide(lab, a, b):
    async with sessions(lab, a, b):
        p = await guest(lab.browser)
        try:
            x = lab.tag + "-collide"
            await send(p, x)
            key = await prefix(p)
            if not re.fullmatch("[a-zA-Z0-9-]{8}", key):
                raise ValueError("missing guest")
            await a.staff.goto(PORTAL + "staff/visitors/", wait_until="domcontentloaded")
            row = a.staff.locator("tbody tr").filter(has_text=key)
            await row.get_by_text(re.compile("查看会话|查看聊天")).first.click()
            await a.panel.get_by_text(x, exact=False).first.wait_for(state="attached")
            await a.guard(x)
            start = await team(a, b)
            a.opened[x] = key
            span = await together(
                lambda: button(a.staff, "接手会话").first.click(timeout=2500),
                lambda: p.get_by_role("button", name=HAND).first.click(timeout=2500),
            )
            await asyncio.sleep(0.9)
            await send(p, x + "-after")
            await a.guard(x)
            end = await team(a, b)
            await b.staff.get_by_role("button", name=re.compile(r"^待接待\s*\d+$")).first.click()
            await asyncio.sleep(0.7)
            observe(
                lab,
                "SEAT-03",
                dict(
                    主动申请并发=span,
                    单接入=same(delta(start, end), [1, 0]),
                    无待接残留=count(await b.staff.get_by_text(key, exact=True).count(), 0),
                ),
            )
            await a.end(x)
        finally:
            await p.context.close()


async def leave(lab, a, b, account):
    async with sessions(lab, a, b) as create:
        p, x, _ = await create(a, "offline")
        confirm = await transfer_button(lab, a, x, b.operator)
        await button(b.staff, "退出登录").first.click()
        await b.staff.locator("input[type=password]").first.wait_for()
        try:
            await asyncio.sleep(1)
            if await confirm.is_visible() and await confirm.is_enabled():
                await confirm.click()
            await send(p, x + "-tail")
            await asyncio.sleep(1)
            rejected = bool(re.search("离线|失败|不可用|无法转接|不在线", await body(a.staff)))
            await a.staff.keyboard.press("Escape")
            await a.guard(x)
            observe(
                lab,
                "FLOW-09",
                dict(
                    资格失效=count(await b.staff.locator("input[type=password]").count()),
                    失败可见=count(int(rejected)),
                    归属明确=count(int(await active(a, x))),
                    补充唯一=count((await messages(a.panel)).count(x + "-tail")),
                ),
            )
        finally:
            await b.staff.context.close()
            await b.login(*account)
        await a.end(x)


async def old_archive(lab, a, b):
    async with sessions(lab, a, b) as create:
        p, x, key = await create(a, "old")
        await a.end(x)
        y = x + "-new"
        await accept(b, p, y)
        hit = await owned_history(a, x, key, operator=a.operator)
        foreign = None
        if hit:
            try:
                foreign = await owned_history(b, x, key, operator=a.operator)
            except Exception:
                lab.note("乙未找到旧轮，不能据此推断登记权限")
        await b.guard(y)
        if hit:
            observe(
                lab,
                "CHAT-05",
                dict(
                    旧轮可查=count(hit["words"].count(x)),
                    新轮独立=count(hit["words"].count(y), 0),
                    乙权不变=count(int(await active(b, y))),
                    登记权限=same([hit["registration"], foreign["registration"]], [1, 0])
                    if foreign
                    and hit["registration"] is not None
                    and foreign["registration"] is not None
                    and hit["operator_matches"]
                    and foreign["operator_matches"]
                    else None,
                ),
                details={
                    "owner_action": hit["registration"],
                    "peer_action": foreign["registration"] if foreign else None,
                    "matched_old_round": bool(foreign),
                },
                reason="仅核对原轮详情和可操作入口，未触发成交",
            )
        await b.end(y)


async def cancel_account(lab, a, b):
    page = await lab.staff.context.new_page()
    page.set_default_timeout(5500)
    try:

        async def current():
            await page.goto(PORTAL + "staff/accounts/", wait_until="domcontentloaded")
            match = page.locator("tbody tr").filter(has_text=a.operator)
            await match.first.wait_for()
            if await match.count() != 1:
                raise ValueError("unknown fixture")
            return match, await match.inner_text()

        row, before = await current()
        confirmed = []
        for op in ("重置密码", "设为管理员", "停用"):
            await button(row, op).first.click()
            dlg = page.locator(DIALOG).first
            await dlg.wait_for()
            confirmed.append(
                int(a.operator in await dlg.inner_text() and await dlg.locator("input[type=password]").count() == 1)
            )
            await page.keyboard.press("Escape")
            await dlg.wait_for(state="hidden")
        _, after = await current()
        await return_to_inbox(a)
        observe(
            lab,
            "ACC-12",
            dict(
                三类确认=same(confirmed, [1, 1, 1]),
                取消无变更=count(int(before == after)),
                旧端在线=count(await button(a.staff, "退出登录").count()),
            ),
        )
    finally:
        await page.close()


async def experiments(lab, a, b, chosen, accounts):
    from app.services.eval.care_templates import templates, TEMPLATE_KEYS, statistics

    from app.services.eval.care_presence import stale_notice, one_operator, disconnected

    import os
    from app.services.eval.care_alerts import preferences, privacy
    from app.services.eval.care_seat_phone import credentials

    async def switched(lab, a, b):
        await privacy(lab, a, b, accounts)

    async def presence(lab, a, b):
        await one_operator(lab, a, b, accounts[0])

    async def reconnect(lab, a, b):
        await disconnected(lab, a, b, accounts[0])

    async def offline(lab, a, b):
        await leave(lab, a, b, accounts[1])

    async def invite(lab, a, b):
        for case in sorted(chosen & {"VIS-03", "VIS-05", "SEAT-02"}):
            await lab.attempt(case, lambda k=case: proactive(lab, a, b, k))
            if lab.snapshot.get("unsafe") or a.opened or b.opened:
                break

    for names, fn in [
        ("ACC-12", cancel_account),
        ("KPI-08", statistics),
        (TEMPLATE_KEYS, templates),
        ("SEAT-01", duplicate),
        ("SEAT-06", round_trip),
        ("INB-01 SEAT-09 SEAT-10", paired),
        ("SEAT-13 INB-06", changing),
        ("CHAT-05", old_archive),
        ("VIS-03 VIS-05 SEAT-02", invite),
        ("SEAT-15", concurrent_member),
        ("SEAT-03", collide),
        ("SEAT-16", repeat),
        ("SEAT-05", race_end),
        ("SEAT-07", lost_ack),
        ("FLOW-09", offline),
        ("NTF-02", stale_notice),
        ("NTF-03", presence),
        ("SEAT-17", reconnect),
        ("RBA-07", preferences),
        ("RBA-08", switched),
    ]:
        if not chosen.intersection(names.split()):
            continue
        if lab.snapshot.get("unsafe") or a.opened or b.opened:
            break
        if names in {"RBA-07", "RBA-08"} and (
            os.getenv(f"QA_CARE_TEMPORARY_{lab.es.project_id}") != "1"
            or not credentials(lab.es.project_id, lab.operator)
        ):
            lab.missing(names, "需两名独立临时测试坐席", "BLOCKED_RESOURCE")
            continue
        if names in {"SEAT-07", "SEAT-17"} and not lab.scope.get("controlled"):
            lab.missing(names, "未授权受控故障", "BLOCKED_PERMISSION")
            continue
        if names == "SEAT-15" and not lab.scope.get("member_write"):
            lab.missing(names, "未授权专用会员写入", "BLOCKED_PERMISSION")
            continue

        async def run(action=fn):
            await asyncio.gather(return_to_inbox(a), return_to_inbox(b))
            await action(lab, a, b)

        if lab.scope.get("gap_suite"):
            await lab.release_idle(a, b)
        lab.note(names)
        await lab.attempt(names, run)
