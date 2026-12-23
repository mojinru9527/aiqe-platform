"""Two real guests, one operator, independent page contexts and message ledgers."""

from __future__ import annotations
import asyncio
import re
from app.services.eval.care import PORTAL, WEB
from app.services.eval.care_journey import HAND, body, button, field, guest, ledger, messages, prefix, send, settled


_STATUS_LABELS = {
    "Agent connected": "active",
    "人工客服已接入": "active",
    "Waiting for an agent": "waiting",
    "等待人工": "waiting",
    "等待人工客服": "waiting",
}


async def visitor_state(page):
    """Ignore chat content and ambiguous transitions between queue states."""
    labels = await page.locator("p.text-warning:visible,p.text-success:visible").evaluate_all(
        """nodes=>nodes.filter(e=>!e.closest('article,[aria-hidden=true],[inert],.chat-bubble'))
        .map(e=>[e.classList.contains('text-success'),e.classList.contains('text-warning'),e.innerText.trim()])"""
    )
    known = [(success, warning, _STATUS_LABELS[text]) for success, warning, text in labels if text in _STATUS_LABELS]
    if len(known) != 1:
        return None
    success, warning, state = known[0]
    return state if success != warning and success == (state == "active") else None


async def waiting(page):
    return await visitor_state(page) == "waiting"


async def active(page):
    return await visitor_state(page) == "active"


async def queue(lab, page, tag, double=False):
    for _ in range(16):
        key = await prefix(page)
        if key and tag in await body(page):
            break
        await asyncio.sleep(0.25)
    if not re.fullmatch("[a-zA-Z0-9-]{8}", key) or tag not in await body(page):
        raise ValueError("guest")
    action = page.get_by_role("button", name=HAND).first
    await action.wait_for()
    lab.opened[tag] = key
    if double:
        await action.dblclick(delay=50)
    else:
        await action.click()
    await asyncio.sleep(0.7)
    return key


async def reload(page):
    await page.reload(wait_until="domcontentloaded")
    await field(page).wait_for()
    await asyncio.sleep(0.85)


async def archive(lab, key):
    page = await lab.staff.context.new_page()
    page.set_default_timeout(4500)
    try:
        await page.goto(PORTAL + "staff/history/", wait_until="domcontentloaded")
        await page.locator("tr").filter(has_text=key).first.get_by_text("查看记录").click()
        await page.locator("article").first.wait_for()
        await asyncio.sleep(0.6)
        for _ in range(4):
            more = page.get_by_role("button", name=re.compile("更早|加载更多|查看更多")).first
            if not await more.is_visible() or not await more.is_enabled():
                break
            before = await page.locator("article").count()
            await more.click(timeout=2200)
            await asyncio.sleep(0.45)
            if await page.locator("article").count() <= before:
                break
            await asyncio.sleep(0.55)
        return await messages(page)
    finally:
        await page.close()


async def safe_archive(lab, key, cases):
    from app.services.eval.care_journey import issue

    try:
        return await archive(lab, key)
    except Exception as exc:
        lab.note(issue(exc))
        lab.missing(cases, "归档未取得：" + issue(exc))
        return None


async def queue_counts(lab):
    text = await body(lab.staff)
    numbers = [re.search(k + r"\s*(\d+)", text) for k in ["待接待", "接待中"]]
    if not all(numbers):
        return None
    return tuple(int(n.group(1)) for n in numbers)


async def dialogue(lab):
    a = await guest(lab.browser)
    x, y = lab.tag + "-A", lab.tag + "-B"
    extended = lab.scope["extended"]
    first = x + " 比赛只有声音，没有画面"
    await send(a, first)
    if extended:
        await settled(lambda: messages(a), first)
        await lab.attempt("VIEW-02", lambda: choose_language(lab, a, x))
        words = [
            "联系人工客服",
            "Please connect me to a human agent.",
            "比分不对，找人工",
            "已付还在看广告",
            "重复扣费了",
        ]
        for word in words:
            await send(a, word)
            await settled(lambda: messages(a), word)
        other = await guest(lab.browser, a.context)
        b = await guest(lab.browser)
        lab.record("OPEN-01", 同访客恢复=first in await body(other), 访客隔离=x not in await body(b))
        await field(a).fill("未提交" + x)
    robot = not await waiting(a) and not await active(a) and await a.get_by_role("button", name=HAND).first.is_visible()
    ax = await queue(lab, a, x, extended)
    queued = await waiting(a)
    one = x + "-WAIT 比赛只有声音\n02"
    two = x + "-安卓补充"
    if extended:
        await field(a).fill(one.splitlines()[0])
        await field(a).press("Shift+Enter")
        await field(a).press_sequentially("02")
        premature = one.splitlines()[0] in await messages(a)
        await field(a).press("Enter")
        await asyncio.sleep(0.55)
        await send(a, two)
        await reload(a)
        await send(b, y + "-LIVE")
        by = await queue(lab, b, y)
        await send(b, y + "-WAIT")
        await lab.attempt("DESK-01 DESK-02", lambda: search(lab, ax, by, y))
    await lab.pick(x)
    panel = await lab.panel.inner_text()
    readonly = not await field(lab.panel).is_visible() or not await field(lab.panel).is_editable()
    can = await button(lab.staff, "接手会话").first.is_visible()
    if extended:
        arows = await messages(a)
        count = await lab.staff.get_by_text(ax, exact=True).count()
        # The detail header can repeat the short ID, count only the inbox list.
        singles = await lab.staff.get_by_text(ax, exact=True).evaluate_all(
            "es=>es.filter(e=>!e.closest('.agent-chat,aside.user-info')).length"
        )
        lab.record(
            "WAIT-01",
            双页等待=queued and await waiting(other),
            未提交草稿隔离="未提交" + x not in panel,
            唯一排队行=(singles, 1),
            details={"matches": count},
        )
        lab.record("WAIT-02", 换行未提交=not premature, 一次留言=(arows.count(one), 1), 工作台可见=one in panel)
        lab.record("WAIT-03", 刷新仍等待=await waiting(a), 不重复=(arows.count(one), 1), 排队行=(singles, 1))
        lab.record("WAIT-05", 接手前只读=can and readonly and two in panel)
        lab.record("OPEN-03", 文字不入队=robot and all(t in panel for t in words[:2]), 点击后待接=queued and can)
        lab.record("OPEN-04", 普通咨询=robot and first in panel, 补充可查=two in panel and can)
        lab.record("OPEN-05", 付款问题可见=all(t in panel for t in words[-2:]) and can)
        lab.record("FLOW-02", 投诉不排队=robot and words[2] in panel, 申请后可接=can and queued)
        info = await lab.staff.locator("aside.user-info:visible").all_inner_texts()
        lab.record(
            "DESK-03",
            来源语言状态=all(t in "".join(info) for t in ("直接访问", "中文", "待接待")),
            未登录=bool(re.search(r"用户 ID\s*(—|-)|未登录|匿名", "".join(info))) if info else None,
        )
        await lab.pick(y)
        before = await lab.panel.inner_text()
        lab.record(
            "WAIT-04",
            双访客等待=await waiting(b) and await waiting(a) and ax != by,
            留言隔离=y + "-WAIT" in before and x not in before and y not in panel,
        )
        third = None
        if lab.scope["controlled"]:
            third = await guest(lab.browser)
            tag = lab.tag + "-C"
            await send(third, tag + "-第三人")
            await queue(lab, third, tag)
            await send(third, tag + "-WAIT")
        await lab.pick(x)
        counts = await queue_counts(lab)
    await lab.take(x)
    await asyncio.sleep(0.55)
    joined = await active(a)
    lab.record("FLOW-03", 发言前已接入=joined)
    reply = x + "-已接待"
    await lab.say(x, reply)
    ping = x + "-已收到"
    await send(a, ping)
    delivered = ledger(await messages(a), [reply, ping]) and ledger(await messages(lab.panel), [reply, ping])
    await reload(a)
    restored = await active(a) and ledger(await messages(a), [reply, ping])
    if extended:
        lab.record(
            "REST-02",
            恢复正文及顺序=restored and ledger(await messages(other), [reply, ping]),
            无串话=y not in await body(a),
            另页人工=await active(other),
        )
        lab.record(
            "FLOW-07",
            等待中留言恢复=queued and two in await body(a),
            回复前接入=joined,
            已确认全员离线=None,
            reason="当前测试坐席在线，无法验证全员离线",
        )
        lab.rows.get(("FLOW-07", WEB), {}).update(gap="BLOCKED_RESOURCE")
        if third:
            still = await waiting(third)
            await reload(third)
            lab.record(
                "WAIT-08",
                第三人重连仍等待=still and await waiting(third),
                第二人持续等待=await waiting(b),
                首位已接入=joined and not await waiting(a),
                留言一次=((await messages(third)).count(tag + "-WAIT"), 1),
            )
        await dual(lab, a, b, x, y, by, counts)
        if third:
            await lab.pick(tag)
            await lab.take(tag)
            await lab.end(tag)
            await third.context.close()
            await lab.pick(x)
        await lab.attempt("QUICK-01 QUICK-02 DESK-07", lambda: desk_tools(lab, a, x))
        order = await concurrent(lab, a, x)

        await lab.attempt("MSG-06 MSG-07 MSG-08 MSG-09 MSG-03 IM-04", lambda: boundary(lab, a, x))
        await lab.attempt("VIEW-01 VIEW-02 VIEW-03 VIEW-05 VIEW-06", lambda: languages(lab, a, x, reply))
        await lab.attempt("HIST-03 HIST-04 HIST-05 HIST-06 HIST-07 REST-07", lambda: history(lab, a, x))
        await other.close()
        await a.close()
        late = x + "-离线回复"
        await lab.say(x, late)
        a = await guest(lab.browser, a.context)
        await send(a, x + "-回来")
        lab.record(
            "REST-06",
            重开人工=await active(a),
            离线回复和继续交流=ledger(await messages(a), [late, x + "-回来"])
            and x + "-回来" in await lab.panel.inner_text(),
        )
    draft = x + "-新一轮"
    await field(a).fill(draft)
    await lab.end(x)
    finished = not await active(a) and await a.get_by_role("button", name=HAND).first.is_visible()
    lab.record(
        "CARE-E2E",
        details={"conversation": ax, "messages": [reply, ping]},
        等待=queued,
        接入=joined,
        双向送达=delivered,
        重开=restored,
        恢复机器人=finished,
    )
    if extended:
        lab.record("REST-04", 标识消失=finished, 未自动发送=draft not in await messages(a))
        saved = await field(a).input_value() == draft
        await send(a, draft)
        archived = await safe_archive(lab, ax, "IM-03 FLOW-01 REST-05")
        partial = not archived or one not in archived
        lab.record(
            "IM-03",
            双向十条顺序隔离=len(order) == 10,
            归档顺序一致=None if partial else ledger(archived, order),
            details={"archive_count": len(archived)},
        )
        lab.record(
            "FLOW-01",
            两条补充可见=one in panel and two in panel,
            回复接入结束=delivered and joined and finished,
            归档=None if partial else ledger(archived, [one, two, reply, ping]),
            details={"archive_count": len(archived)},
        )
        in_bot = not await active(a) and not await waiting(a)
        draft_ok = (await messages(a)).count(draft) == 1
        await lab.attempt(
            "OPS-01 OPS-02 OPEN-02 REST-05",
            lambda: proactive(
                lab,
                a,
                x,
                ax,
                by,
                robot and queued,
                (saved and in_bot and draft not in archived and draft_ok) if not partial else None,
            ),
        )


async def search(lab, ax, by, y):
    box = lab.staff.locator("input[type=search]:visible").first
    empty = False
    results = []
    for text in ["none-" + lab.tag, y + "-WAIT", ax, lab.tag, ""]:
        await box.fill(text)
        await asyncio.sleep(0.8)
        content = await body(lab.staff)
        results.append([ax in content, by in content])
        if not any(results[-1]) and len(results) == 1:
            empty = bool(re.search("没有|暂无|未找到|无匹配", content))
    lab.record("DESK-01", 空态反馈=not any(results[0]) and empty, 恢复=all(results[-1]))
    lab.record(
        "DESK-02",
        details={"matches": results},
        依次命中=(results[1:], [[False, True], [True, False], [True, True], [True, True]]),
    )


async def dual(lab, a, b, x, y, by, counts):
    still = await waiting(b)
    draft1, draft2 = "甲" * 26, "乙" * 22
    await field(lab.panel).fill(draft1)
    await lab.pick(y)
    await lab.take(y)
    clean = not await field(lab.panel).input_value()
    await asyncio.sleep(0.5)
    final = await queue_counts(lab)
    lab.record(
        "WAIT-06",
        分别接入=still and await active(a) and await active(b),
        待接减二并增加两席=final == (counts[0] - 2, counts[1] + 2) if counts and final else None,
    )
    live = y + "-B-LIVE"
    await lab.say(y, live)
    await field(lab.panel).fill(draft2)
    await lab.pick(x)
    d1 = await field(lab.panel).input_value()
    await lab.pick(y)
    d2 = await field(lab.panel).input_value()
    lab.record("DESK-05", 甲草稿还原=d1 == draft1, 乙草稿还原=d2 == draft2, details={"lengths": [len(d1), len(d2)]})
    await lab.pick(x)
    box = field(lab.panel)
    await box.fill("焦点")
    await box.press_sequentially("/?")
    await send(b, y + "-update")
    await asyncio.sleep(0.55)
    held = await box.evaluate("e=>e===document.activeElement")
    typed = await box.input_value() == "焦点/?"
    separate = y not in await lab.panel.inner_text()
    await box.fill("")
    await lab.pick(y)
    lab.record(
        "DESK-06",
        焦点保持=held,
        草稿保持=typed,
        更新隔离=separate and y + "-update" in await lab.panel.inner_text(),
    )
    await lab.end(y)
    history_b = await safe_archive(lab, by, "DESK-04 REST-03")
    if history_b is None:
        await lab.pick(x)
        return
    lab.record(
        "DESK-04",
        草稿隔离=clean,
        单次送达=((await messages(b)).count(live), 1),
        无串话=live not in await body(a) and not any(x in r for r in history_b),
        归档=(history_b.count(live), 1),
    )
    lab.record("REST-03", 甲仍在接待=await active(a), 乙已结束=not await active(b), 归档=live in history_b)
    await lab.pick(x)


async def boundary(lab, a, x):
    series = [x + "-同文"] * 2 + [x + f"-序{i}" for i in range(3)]
    for word in series:
        await send(a, word)
    lab.record(
        "MSG-06", 访客顺序=ledger(await messages(a), series), 工作台顺序=ledger(await messages(lab.panel), series)
    )
    mixed = x + "-繁體⚽️ English, हिंदी العربية 🇧🇷 <>& '"
    await send(a, mixed)
    lab.record("MSG-07", 工作台完整一次=((await messages(lab.panel)).count(mixed), 1))
    long = x + "w" * 336
    await send(a, long)
    bubble = a.locator("article").filter(has_text=long).first
    fits = await bubble.evaluate(
        "e=>[e,...e.querySelectorAll('.chat-bubble,p'),document.documentElement].every(n=>n.scrollWidth<=n.clientWidth+2)"
    )
    lab.record("MSG-08", 长串不溢出=fits, 完整送达=long in await messages(lab.panel))
    box = field(lab.panel)
    await box.fill("   ")
    disabled = (
        not await button(lab.staff, "发送消息").first.is_enabled(timeout=1200)
        if await button(lab.staff, "发送消息").count()
        else None
    )
    await box.fill(x + "-坐席")
    await box.press("Shift+Enter")
    early = x + "-坐席" in await messages(a)
    await box.press_sequentially("02")
    await box.press("Enter")
    await asyncio.sleep(0.55)
    lab.record(
        "MSG-09", 空白禁发=disabled, 换行未发=not early, 一条多行=((await messages(a)).count(x + "-坐席\n02"), 1)
    )
    vals = []
    for size in (1999, 2000, 2001):
        start = x + str(size) + "中文أ⚽\n"
        content = start + "测" * (size - len(start))
        await field(a).fill("")
        await field(a).focus()
        await a.keyboard.insert_text(content)
        await asyncio.sleep(0.3)
        pasted = await field(a).input_value()
        if size < 2001:
            if pasted != content:
                vals.append(False)
                continue
            await field(a).press("Enter")
            await asyncio.sleep(0.6)
            vals.append(ledger(await messages(lab.panel), [content]))
        else:
            hint = bool(re.search("2000|2,000|超出|字数|过长|超长", await body(a)))
            # Do not send a silently truncated value.
            corrected = x + "-修正" + "测" * (2000 - len(x + "-修正"))
            await send(a, corrected)
            await reload(a)
            user, staff = await messages(a), await messages(lab.panel)
            fixed = ledger(user, [corrected]) and ledger(staff, [corrected])
            clean = not any(start in r for r in user + staff)
            lab.record(
                "IM-04",
                边界完整=all(vals),
                超限提示=hint,
                原文可修改=pasted == content,
                修正送达=fixed and clean,
                details={"accepted": vals, "pasted": len(pasted)},
            )
            base = lab.snapshot.get("desktop", {}).get("MSG-02")
            if base:
                from app.services.eval.care import result
                from app.services.eval.evidence import check

                lab.snapshot["desktop"]["MSG-02"] = result(
                    WEB,
                    [
                        *base["assertions"][:1],
                        check("超限原文可编辑", pasted == content, True),
                        check("超限未提交且合法修正送达", clean and fixed, True),
                    ],
                    base["device"],
                )
            lab.record("MSG-03", 非法值未显示=clean, 修正一次=fixed, 无错误残留="重试" not in await body(a))


async def languages(lab, a, x, reply):
    draft = x + "-语言草稿"
    await field(a).fill(draft)
    menu = a.locator("button:visible").first
    await menu.click()
    await a.keyboard.press("Escape")
    await asyncio.sleep(0.25)
    lab.record(
        "VIEW-01",
        焦点返回=await menu.evaluate("e=>e===document.activeElement"),
        无溢出=await a.evaluate("document.documentElement.scrollWidth<=innerWidth"),
        菜单关闭=not await a.get_by_text("English", exact=True).first.is_visible(),
    )
    before = await messages(a)

    async def preserved():
        current = await messages(a)
        return len(current) == len(before) and [t for t in current if x in t] == [t for t in before if x in t]

    selected = []
    for lang in (
        "English",
        "العربية",
        "हिन्दी",
        "বাংলা",
        "Indonesia",
        "Español",
        "Português (Brasil)",
        "Português (Portugal)",
        "简体中文",
    ):
        target = a.locator("button:visible").filter(has_text=lang).last
        if not await target.is_visible():
            await menu.click()
        await target.click()
        await asyncio.sleep(0.22)
        selected.append(
            (
                await field(a).get_attribute("placeholder"),
                await field(a).input_value() == draft,
                await preserved(),
            )
        )
    lab.record(
        "VIEW-06",
        原文保留=reply in before and all(t[2] for t in selected),
        切换生效=len(set(t[0] for t in selected)) > 1,
    )
    await field(a).fill("")


async def history(lab, a, x):
    # One paced, bounded transcript. Never retry an ambiguous submission.
    for i in range(34):
        word = x + f"-历史{i:02}"
        await lab.say(x, word)
        if word not in await messages(a):
            await settled(lambda: messages(a), word)
    await reload(a)
    more = button(a, "查看更早的消息").first
    await more.wait_for(state="attached")
    transcript = a.locator(".transcript").first
    await field(a).fill(x + "-上翻草稿")
    await transcript.evaluate("e=>e.scrollTop=0")
    await asyncio.sleep(0.35)
    anchor = """e=>{let r=e.getBoundingClientRect();
        return [...e.querySelectorAll('article')]
          .filter(z=>z.getBoundingClientRect().bottom>r.top&&z.getBoundingClientRect().top<r.bottom)
          .map(z=>(z.querySelector('.chat-bubble p')||z).innerText)}"""
    shown = await transcript.evaluate(anchor)
    first = await messages(a)
    late = [x + "-插入1", x + "-插入2"]
    for text in late:
        await lab.say(x, text)
    after = await messages(a)
    stable = await transcript.evaluate(anchor)
    alert = re.compile(r"新消息|最新消息|条未读")
    signal = await a.get_by_text(alert).count()
    focus = await a.evaluate("document.activeElement?.tagName")
    newer = [x + f"-追加{i}" for i in range(6)]
    for text in newer:
        await lab.say(x, text)
    after_all = await messages(a)
    stable = await transcript.evaluate(anchor)
    await more.click()
    await asyncio.sleep(0.75)
    now = await transcript.evaluate(anchor)
    full = await messages(a)
    lab.record(
        "HIST-04",
        首条可见消息保持=next((t for t in stable if x in t), None) in now
        if stable and full and len(full) > len(after) and any(x in t for t in stable)
        else None,
        details={"before": len(after), "after": len(full)},
    )
    lab.record(
        "HIST-05",
        近端未覆盖=ledger(full, [t for t in after_all if x in t]) and len(full) > len(after),
        新增顺序=ledger(full, [*late, *newer]),
    )
    saved = await field(a).input_value() == x + "-上翻草稿"
    await transcript.evaluate("e=>e.scrollTop=e.scrollHeight")
    await asyncio.sleep(0.35)
    lab.record(
        "HIST-06",
        阅读位置保持=shown[0] in stable if shown else None,
        新增一次=after == first + late,
        回底可见=newer[-1] in await transcript.evaluate(anchor),
    )
    lab.record(
        "HIST-07",
        可感知新消息=signal > 0,
        回底提示消除=(await a.get_by_text(alert).count(), 0),
        焦点未被抢走=focus == "TEXTAREA",
        details={"signals": signal},
    )
    await reload(a)
    retained = await field(a).input_value() == x + "-上翻草稿"
    lab.record(
        "REST-07",
        上翻保留草稿=saved,
        未发送=x + "-上翻草稿" not in await messages(a),
        details={"retained_after_refresh": retained},
    )
    await more.click()
    await asyncio.sleep(0.7)
    numbered = [x + f"-历史{i:02}" for i in range(34)]
    observed = [numbered.index(t) for t in full if t in numbered]
    lab.record(
        "HIST-03",
        details={"numbered": observed},
        历史恢复=full == await messages(a) and len(full) > len(first),
        顺序完整=ledger(full, numbered),
    )


async def proactive(lab, a, x, ax, by, robot, draft):
    page = lab.staff
    for i in range(2):
        await page.goto(PORTAL + "staff/visitors/", wait_until="domcontentloaded")
        await page.get_by_text("机器人接待", exact=False).first.click()
        row = page.locator("tr").filter(has_text=ax).first
        await row.get_by_text("查看会话").click()
        await asyncio.sleep(0.5)
        await lab.guard(x)
        if not i:
            lab.record(
                "OPS-01",
                只读=not await active(a) and await button(page, "接手会话").first.is_visible(),
                另一访客未命中=(await page.locator("tr").filter(has_text=by).count(), 0),
            )
        lab.opened[x] = ax
        await lab.take(x)
        await asyncio.sleep(0.45)
        joined = await active(a)
        await lab.end(x)
        ended = not await active(a)
        if not i:
            lab.record("OPEN-02", 普通文本与点击=robot, 主动接入=joined)
            lab.record("REST-05", 草稿恢复发送=draft, 可再接入=joined)
            previous = joined and ended
        else:
            lab.record("OPS-02", 接入结束重接=previous and joined and ended)


async def desk_tools(lab, a, x):
    page = lab.staff
    await lab.guard(x)
    box = field(lab.panel)
    await box.fill("草稿")
    try:
        await button(page, "转接").first.click()
        await asyncio.sleep(0.28)
        confirm = button(page, "确认转接").first
        disabled = await confirm.is_disabled()
        await page.keyboard.press("Escape")
        await asyncio.sleep(0.24)
        await lab.guard(x)
        lab.record(
            "DESK-07",
            禁止空转接=disabled,
            取消后仍接待=await active(a) and await box.is_editable(),
            无离线候选=bool(re.search("无可|暂无|没有", await body(page))) or None,
        )
        await button(page, "快捷回复").first.click()
        template = "请稍等，我帮您查询一下。"
        await button(page, template).first.click()
        text = await box.input_value()
        await box.fill(text + x)
        lab.record(
            "QUICK-01",
            追加而未覆盖=text.startswith("草稿") and template in text,
            未误发=template not in await body(a),
            可编辑=await box.input_value() == text + x,
        )
        await box.fill("")
        await button(page, "我的快捷回复").first.click()
        area = page.locator("dialog:visible textarea,[role=dialog]:visible textarea")
        await button(page, "添加回复").first.click()
        flags = []
        for value in ("", "   ", "边", "界" * 2000):
            await area.last.fill(value)
            flags.append(await button(page, "保存").first.is_enabled())
        lab.record("QUICK-02", 保存状态=(flags, [False, False, True, True]))
        # Do not save changes to any shared template.
    finally:
        await page.keyboard.press("Escape")
        if await box.is_visible():
            await box.fill("")


async def concurrent(lab, a, x):
    visitors = [x + "-T" + str(i) for i in range(5)]
    replies = [x + "-U" + str(i) for i in range(5)]
    for u, v in zip(visitors, replies, strict=True):
        await asyncio.gather(send(a, u), lab.say(x, v))
    rows = await messages(a)
    staff = await messages(lab.panel)
    order = [r for r in rows if r in visitors + replies]
    return order if ledger(rows, visitors) and ledger(rows, replies) and ledger(staff, order) else []


async def guest_menu(lab, x):
    # A quick question can disappear after the first free-text message.
    a = await guest(lab.browser)
    try:
        question = a.get_by_role("button", name=re.compile("买.*VIP|购买方式|如何购买|开通.*VIP", re.I)).first
        await question.wait_for(timeout=3000)
        label = (await question.inner_text()).strip()
        title = "怎么买 VIP？" if label == "购买方式" else label
        draft = x + "-未发"
        await field(a).fill(draft)
        await field(a).blur()
        await asyncio.sleep(0.5)
        if not await question.is_visible():
            lab.missing("OPEN-06", "输入草稿后快捷提问入口隐藏，无法验证组合操作", "NEEDS_REVIEW")
            return
        await question.click()
        await asyncio.sleep(1.2)
        kept = await field(a).input_value() == draft
        agent = await active(a) or await waiting(a)
        count = (await messages(a)).count(title)
        await send(a, title)
        await asyncio.sleep(0.8)
        lab.record(
            "OPEN-06",
            草稿不变=kept,
            未误发=draft not in await messages(a),
            仍为机器人=not agent and not await active(a) and not await waiting(a),
            问题一次=(count, 1),
            手输再次送达=((await messages(a)).count(title), 2),
        )
    finally:
        await a.context.close()


async def arabic(lab):
    a = await guest(lab.browser)
    try:
        await a.set_viewport_size({"width": 320, "height": 700})
        await a.locator("button:visible").first.click()
        await a.locator("button:visible").filter(has_text="العربية").last.click()
        await asyncio.sleep(0.4)
        rtl = await field(a).evaluate("e=>getComputedStyle(e).direction==='rtl'||document.documentElement.dir==='rtl'")
        visible = await a.locator("button:visible").evaluate_all(
            "bs=>bs.length>0&&bs.every(b=>{const r=b.getBoundingClientRect();return r.left>=-1&&r.right<=321})"
        )
        text = "كيف أشتري VIP؟"
        await send(a, text)
        received = False
        for _ in range(12):
            if text in await messages(a):
                received = True
                break
            await asyncio.sleep(0.25)
        await a.locator("button:visible").first.click()
        await a.locator("button:visible").filter(has_text="简体中文").last.click()
        await asyncio.sleep(0.85)
        lab.record(
            "VIEW-03",
            details={"before_switch": received},
            阿语方向=rtl,
            按钮未越界=visible,
            切换前后原文=received and text in await messages(a),
            仍为机器人=not await waiting(a) and not await active(a),
        )
    finally:
        await a.context.close()


async def choose_language(lab, a, x):
    draft = x + "-访客切换"
    await field(a).fill(draft)
    before = [t for t in await messages(a) if x in t]
    labels = []
    preserved = []
    for lang in (
        "English",
        "العربية",
        "हिन्दी",
        "বাংলা",
        "Indonesia",
        "Español",
        "Português (Brasil)",
        "Português (Portugal)",
        "简体中文",
    ):
        await a.locator("button:visible").first.click()
        await a.locator("button:visible").filter(has_text=lang).last.click()
        await asyncio.sleep(0.3)
        current = await messages(a)
        preserved.append(
            bool(before) and [t for t in current if x in t] == before and await field(a).input_value() == draft
        )
        labels.append(
            await a.locator("button:visible").evaluate_all(
                "bs=>bs.map(b=>b.innerText.trim()).filter(Boolean).join('|')"
            )
        )
    lab.record("VIEW-02", 界面语种发生变化=len(set(labels)) >= 8, 历史草稿保留=all(preserved))
    await field(a).fill("")
