"""Business probes confined to this evaluation's own marked visitors."""

from __future__ import annotations

import asyncio
import re

from app.services.eval.care import PORTAL
from app.services.eval.care_archive import owned_history
from app.services.eval.care_events import count, same, observe, present, series
from app.services.eval.care_journey import guest, button, field, send, messages, settled
from app.services.eval.care_retest import accept
from app.services.eval.care_routes import DESK
from app.services.eval.care_timing import fail_post
from app.services.eval.care_translation_flows import preview, confirm
from app.services.eval.care_languages import language


async def translated(lab, visitor, x, second, y):
    await lab.pick(x)
    before = await messages(visitor)
    draft = "请确认直播线路。"
    text = await preview(lab, x, draft, "英语")
    panel = await lab.panel.inner_text()
    await confirm(lab, x, text)
    rows = await settled(lambda: messages(visitor), text)
    other = await messages(second)
    await language(lab.panel, "阿拉伯语")
    after = await messages(visitor)
    observe(
        lab,
        "CHAT-01",
        dict(
            目标可辨=count(int("英语" in panel)),
            预览实收一致=same([len(rows) - len(before), rows.count(text), other.count(text)], [1, 1, 0]),
            原文未泄露=count(rows.count(draft), 0),
            历史不变=count(int(rows == after)),
        ),
    )


async def interrupted(lab, visitor, x, second, y):
    await lab.pick(x)
    before = await messages(visitor)
    original = await messages(second)
    marker = x + "-retry"
    await language(lab.panel, "英语")
    await field(lab.panel).fill(marker)
    async with fail_post(lab.staff, r"/translat") as hits:
        await button(lab.panel, "翻译回复").first.click()
        await asyncio.sleep(1.5)
    if not hits:
        raise ValueError("no controlled failure")
    await lab.pick(y)
    isolated = marker not in await field(lab.panel).input_value()
    await lab.pick(x)
    recovered = await field(lab.panel).input_value() == marker
    clean = before == await messages(visitor) and original == await messages(second)
    delivered = None
    if clean and isolated and recovered:
        await field(lab.panel).fill("")
        reply = x + "-explicit"
        await lab.say(x, reply)
        delivered = same([(await messages(visitor)).count(reply), (await messages(second)).count(reply)], [1, 0])
    observe(
        lab,
        "CHAT-02",
        dict(
            失败未投递=same([int(clean), int(isolated)], [1, 1]), 草稿恢复=count(int(recovered)), 仅本人一次=delivered
        ),
    )


async def switch_translation(lab, a, x, b, y):
    await lab.pick(x)
    note = x + " please check the match"
    await send(a, note)
    line = lab.panel.locator("article").filter(has_text=note).last
    hold = asyncio.Event()
    arrived = asyncio.Event()
    pattern = re.compile("/translat")
    resolved = asyncio.Event()

    async def delay(route):
        arrived.set()
        try:
            response = await route.fetch(timeout=25000)
            await asyncio.wait_for(hold.wait(), 20)
            await route.fulfill(response=response)
            if response.ok:
                resolved.set()
        except Exception:
            await route.abort()

    await lab.staff.route(pattern, delay, times=1)
    try:
        await line.get_by_text("翻译", exact=True).first.click()
        await asyncio.wait_for(arrived.wait(), 16)
        await lab.pick(y)
        hold.set()
        await asyncio.wait_for(resolved.wait(), 30)
        await asyncio.sleep(0.7)
        await lab.guard(y)
        private = note not in await lab.panel.inner_text()
        await lab.pick(x)
        await lab.guard(x)
        second = line.locator(".chat-bubble p").nth(1)
        expanded = False
        if not await second.is_visible():
            expand = line.get_by_text(re.compile("^展开译文$|^显示译文$")).first
            if await expand.is_visible():
                expanded = True
                await expand.click()
            await asyncio.sleep(1)
        first_visible = await second.is_visible()
        retried = False
        if not first_visible:
            retry = line.get_by_role("button", name=re.compile("^(翻译|重试|重新翻译)$"))
            if await retry.count() == 1 and await retry.is_visible() and await retry.is_enabled():
                await lab.guard(x)
                await retry.click()
                retried = True
                try:
                    await second.wait_for(state="visible", timeout=25000)
                except Exception:
                    if not await second.is_visible():
                        lab.note("原消息重试后缺少译文")
        if not await second.is_visible():
            observe(
                lab,
                "INB-08",
                dict(原文保留=count(int(note in await messages(lab.panel)))),
                details={"confirmed_response": True, "retry": retried, "first_visible": first_visible},
                reason="在途回执完成，原消息无可核对译文",
            )
            return
        translated = (await second.inner_text()).strip()
        if not translated or translated == note:
            raise ValueError("no distinct translation")
        collapse = line.get_by_text("收起译文", exact=True)
        collapsed = False
        if await collapse.count() == 1 and await collapse.is_visible():
            await collapse.click()
            await asyncio.sleep(0.35)
            collapsed = not await second.is_visible()
        await lab.pick(y)
        await lab.guard(y)
        private = (
            private and translated not in await lab.panel.inner_text() and note not in await lab.panel.inner_text()
        )
        await lab.pick(x)
        await lab.guard(x)
        exact = note in await messages(lab.panel)
        target = await preview(lab, x, "请切换线路", "英语")
        await confirm(lab, x, target)
        delivered = await settled(lambda: messages(a), target)
        observe(
            lab,
            "INB-08",
            dict(
                译文归位=present([len(translated)]) if collapsed else None,
                原文保留=count(int(exact)),
                他人隔离=same([int(private), (await messages(b)).count(translated)], [1, 0]),
                实收明确=same([delivered.count(target), (await messages(b)).count(target)], [1, 0]),
            ),
            details={
                "confirmed_response": True,
                "expanded": expanded,
                "retry": retried,
                "first_visible": first_visible,
                "collapsed": collapsed,
            },
            reason="首次回切未见译文，显式重试后恢复" if retried else "",
        )
    finally:
        hold.set()
        await lab.staff.unroute(pattern, delay)


async def history(lab, a, x, b, y):
    text = x + " 测试 " + "直播" * 720
    await send(a, text)
    await lab.pick(x)
    token = lab.opened[x]
    await lab.end(x)
    await asyncio.sleep(1)
    hit = await owned_history(lab, x, token)
    if not hit:
        raise ValueError("unbound archive")
    await lab.pick(y)
    observe(
        lab,
        "ARC-06",
        dict(
            历史不可发=count(int(hit["readonly"])),
            长文完整=series(hit["words"], [x, text]),
            未串译文=count(sum(x in s for s in await messages(lab.panel)), 0),
        ),
    )


async def initial_team_count(read):
    # The independent tab can render the search box before its four totals.
    # Wait only before filtering. Never sample again to mask a changed total.
    previous = None
    for _ in range(12):
        current = await read()
        if (
            isinstance(current, list)
            and len(current) == 4
            and all(type(n) is int and n >= 0 for n in current)
            and current[0] >= 2
            and current[2] >= 2
            and current[3] >= 2
            and current == previous
        ):
            return current
        previous = current
        await asyncio.sleep(0.25)
    return None


async def search(lab, a, x, b, y):
    box = lab.staff.locator("input[type=search]:visible").first

    async def tabs():
        return await lab.staff.locator("button:visible").evaluate_all(
            r"els=>els.map(e=>e.innerText.trim()).filter(s=>/^(全部|我的|待接待|接待中)\s*\d+$/.test(s))"
        )

    async def outside(tag):
        return await lab.staff.get_by_text(lab.opened[tag], exact=True).evaluate_all(
            "es=>es.filter(e=>!e.closest('.agent-chat,aside.user-info')).length"
        )

    from app.services.eval.care_competition import tab, tabs as counts

    async with tab(lab) as unfiltered:

        async def team_count():
            # A separate inbox, never the tab counters of the filtered view.
            if await unfiltered.staff.locator("input[type=search]:visible").first.input_value():
                return None
            return await counts(unfiltered)

        before = await initial_team_count(team_count)
        baseline = await tabs()
        try:
            await box.fill(lab.opened[x])
            await asyncio.sleep(0.9)
            filtered = await tabs()
            during = await team_count()
            hits = [await outside(x), await outside(y)]
            for label in ["待接待", "我的"]:
                await lab.staff.get_by_role("button", name=re.compile("^" + label + r"\s*\d+")).first.click()
                await asyncio.sleep(0.5)
        finally:
            await box.fill("")
            await lab.staff.get_by_role("button", name=re.compile(r"^全部\s*\d+")).first.click()
        await asyncio.sleep(0.75)
        current = await tabs()
        after = await team_count()
    observe(
        lab,
        "CHAT-03",
        dict(
            搜索范围=same(hits, [1, 0]),
            页签口径=present([len(filtered)]) if len(filtered) == 4 else None,
            团队不变=same(during[:3], before[:3]) if before and during and after == before else None,
            清空还原=same(current, baseline) if len(baseline) == 4 else None,
        ),
        details={"unfiltered_counts": [before, during, after]},
        reason="" if before and during and after == before else "未筛选独立页计数缺失或期间存在外部变化",
    )


async def notify(lab, a, x, b, y):
    await lab.pick(x)
    box = field(lab.panel)
    marker = x + "-draft"
    await box.fill(marker)
    try:
        m = y + "-incoming"
        await send(b, m)
        await asyncio.sleep(1.1)
        focused = await box.evaluate("el=>el===document.activeElement")
        await lab.guard(x)
        target = await box.input_value() == marker
        permission = await lab.staff.evaluate("typeof Notification==='undefined'?null:Notification.permission")
        delivered = None
        if permission == "denied" and target:
            await lab.say(x, x + "-confirmed")
            delivered = count((await messages(a)).count(x + "-confirmed"))
        observe(
            lab,
            "NTF-01",
            dict(提醒未抢焦点=count(int(focused)), 目标未变=count(int(target)), 拒绝仍可聊=delivered),
            reason="需在临时上下文观测通知拒绝",
            category="BLOCKED_RESOURCE",
        )

    finally:
        await lab.guard(x)
        if await box.input_value() == marker:
            await box.fill("")


def intent_label(text):
    levels = {s for s in re.split(r"[\s·，,（(]+", text) if s in {"普通", "有兴趣", "较高", "高"}}
    return levels.pop() if len(levels) == 1 else None


def personal_intent(text, age):
    # O1/O3: the two fresh guests only sent a random marker and requested help.
    # After 30s an independent benefits-visibility trace would be necessary.
    level = intent_label(text)
    if age is None or not 0 <= age < 30 or level is None:
        return None
    return int(level == "普通")


def visitor_owner(status, owner, operator, card_owned, writable):
    # The visitors table may render the owner within the state cell or only on the linked desk.
    lines = [s.strip() for s in status.splitlines() if s.strip()]
    if not lines or not re.match(r"^(?:接待中|人工接待中?|服务中|人工客服中|已接入)(?:$|[\s·(（])", lines[0]):
        return None
    declarations = re.findall(r"(?:接待客服|客服|处理人)\s*[:：]\s*([^\s)）]+)", status)
    if owner:
        declarations.append(re.sub(r"^(?:接待客服|客服|处理人)\s*[:：]\s*", "", owner))
    if any(value.casefold() not in {operator.casefold(), "我", "本人"} for value in declarations):
        return 0
    return int(card_owned and writable)


async def online(lab, a, x, b, y, starts=None):
    page = await lab.staff.context.new_page()
    try:
        page.set_default_timeout(7500)
        await page.goto(PORTAL + "staff/visitors/", wait_until="domcontentloaded")
        query = page.locator("input[type=search]:visible")
        results = []
        for tag in (x, y):
            token = lab.opened[tag]
            if not token or token == lab.opened[y if tag == x else x]:
                raise ValueError("ambiguous visitor")
            if await query.count() == 1:
                await query.fill(token)
                await asyncio.sleep(0.6)
            row = page.locator("tbody tr").filter(has_text=token)
            await row.first.wait_for()
            if await row.count() != 1:
                raise ValueError("ambiguous visitor")
            cells = await row.first.locator("td").all_inner_texts()
            headers = await page.locator("thead th").all_inner_texts()
            if len(headers) != len(cells):
                raise ValueError("unbound table columns")
            data = {k.strip(): v.strip() for k, v in zip(headers, cells, strict=True)}

            def column(pattern, data=data):
                return next((v for k, v in data.items() if re.search(pattern, k)), "")

            owner = column("接待客服|处理人|当前客服|归属")
            status = column("当前状态|会话状态|接待状态")
            await lab.pick(tag)
            await lab.guard(tag)
            from app.services.eval.care_members import identity

            from app.services.eval.care_competition import active

            card = await identity(lab)
            writable = await active(lab, tag)
            age = asyncio.get_running_loop().time() - starts[tag] if starts else None
            source = column("来源")
            intent = column("购买意向")
            results.append(
                dict(
                    hits=await row.count(),
                    owned=visitor_owner(status, owner, lab.operator, card["owner"], writable),
                    ownership_source="table+desk" if owner else "bound_desk",
                    active=writable,
                    age_ms=round(age * 1000) if age is not None else None,
                    matched=int(not card["logged"] and card["source"] == source) if source and card["source"] else None,
                    intent=personal_intent(intent, age),
                    observed_tier=intent_label(intent),
                )
            )

        def matches(key):
            values = [result[key] for result in results]
            return same(values, [1, 1]) if None not in values else None

        observe(lab, "MC-13", dict(两条可定位=matches("hits"), 状态归属=matches("owned")), details={"rows": results})
        observe(
            lab,
            "VIS-02",
            dict(
                两行独立=count(len(results), 2),
                身份来源一致=matches("matched"),
                意向可核=matches("intent"),
            ),
            details={"rows": results},
            reason="按 O1、O3 检查不足 30 秒的普通咨询，不把人工接入计为购买",
        )
    finally:
        await page.close()


async def visitor_list(lab):
    from app.services.eval.care_journey import prefix

    visitor = await guest(lab.browser)
    page = await lab.staff.context.new_page()
    page.set_default_timeout(7500)
    try:
        x = lab.tag + "-poll"
        await send(visitor, x)
        token = await prefix(visitor)
        if not re.fullmatch("[a-zA-Z0-9-]{8}", token):
            raise ValueError("no token")
        await page.goto(PORTAL + "staff/visitors/", wait_until="domcontentloaded")
        row = page.locator("tbody tr").filter(has_text=token)
        await row.first.wait_for()
        if "VIS-06" in lab.spec["journey"]:
            await page.get_by_role("button", name=re.compile("机器人接待")).first.click()
            await asyncio.sleep(0.6)
            filtered = await row.count()
            if filtered == 1:
                await row.get_by_text(re.compile("查看会话|查看聊天")).first.click()
                await page.locator("article").filter(has_text=x).first.wait_for()
                can_take = await button(page, "接手会话").count()
                await page.go_back(wait_until="domcontentloaded")
                await row.first.wait_for()
                observe(
                    lab,
                    "VIS-06",
                    dict(机器人筛选=count(filtered), 查看不抢接=count(can_take), 返回定位=count(await row.count())),
                )
        if "VIS-01" in lab.spec["journey"]:
            other = await visitor.context.new_page()
            await other.goto(PORTAL, wait_until="domcontentloaded")
            await asyncio.sleep(5.6)
            if await prefix(other) != token:
                raise ValueError("second tab not linked")
            both = await row.count()
            await other.close()
            await asyncio.sleep(5.6)
            one = await row.count()
            await visitor.close()
            for _ in range(4):
                await asyncio.sleep(5.3)
                if not await row.count():
                    break
            observe(
                lab,
                "VIS-01",
                dict(
                    轮询去重=count(both),
                    单页关闭仍在线=count(one),
                    离开可追溯=count(0, 0) if not await row.count() else None,
                ),
                reason="轮询间隔不代表离线期限",
            )
    finally:
        await page.close()
        await visitor.context.close()


async def exercise(lab):
    selected = set(lab.spec["journey"]) & DESK
    if not selected or lab.opened or lab.snapshot.get("unsafe"):
        return
    if selected & {"VIS-01", "VIS-06"}:
        await lab.attempt("VIS-01 VIS-06", lambda: visitor_list(lab))
    if "NEXT-10" in selected:
        lab.missing("NEXT-10", "需专用短时凭据和可控失效时钟，未吊销共享登录", "BLOCKED_RESOURCE")
    actions = [
        ("MC-13 VIS-02", online),
        ("CHAT-03", search),
        ("CHAT-01", translated),
        ("CHAT-02", interrupted),
        ("INB-08", switch_translation),
        ("NTF-01", notify),
        ("ARC-06", history),
    ]
    todo = [(keys, fn) for keys, fn in actions if selected.intersection(keys.split())]
    if not todo:
        return
    pages = []
    try:
        x, y = lab.tag + "-deskA", lab.tag + "-deskB"
        starts = {}
        for key in [x, y]:
            starts[key] = asyncio.get_running_loop().time()
            p = await guest(lab.browser)
            pages.append(p)
            await accept(lab, p, key)
        for keys, fn in todo:
            if keys == "CHAT-02" and not lab.scope["controlled"]:
                lab.missing(keys, "未启用受控失败", "BLOCKED_PERMISSION")
                continue
            if fn is online:
                await lab.attempt(keys, lambda: online(lab, pages[0], x, pages[1], y, starts))
            else:
                await lab.attempt(keys, lambda action=fn: action(lab, pages[0], x, pages[1], y))
    finally:
        await lab.finish_guests()
        for p in pages:
            await p.context.close()
