"""Bounded Test5 retests on disposable contexts. Never retry a business mutation blindly."""

from __future__ import annotations

import asyncio
from functools import partial
import re
from app.services.eval.care import PORTAL
from app.services.eval.care_chat import active, queue, waiting
from app.services.eval.care_journey import HAND, body, button, field, guest, ledger, messages, prefix, send
from app.services.eval.care_scope import FAULT, WEB

DIALOG = "dialog:visible,[role=dialog]:visible"


async def navigate(lab):
    page = await lab.staff.context.new_page()
    page.set_default_timeout(4200)
    try:
        await page.set_viewport_size({"width": 320, "height": 720})
        await page.goto(PORTAL + "staff/history/", wait_until="domcontentloaded")
        trigger = button(page, "打开导航").first
        await trigger.press("Enter")
        await asyncio.sleep(0.45)
        opened = await page.locator('a[href*="/staff/inbox/"]:visible').count() > 0
        await page.keyboard.press("Escape")
        await asyncio.sleep(0.45)
        lab.record(
            "AUTH-06",
            窄屏键盘打开=opened,
            关闭归焦=await trigger.evaluate("e=>e===document.activeElement"),
            无溢出=await page.evaluate("document.documentElement.scrollWidth<=innerWidth"),
        )
        await page.set_viewport_size({"width": 1360, "height": 800})
        await page.goto(PORTAL + "staff/visitors/", wait_until="domcontentloaded")
        await page.locator("main").first.wait_for()
        await asyncio.sleep(0.7)
        await page.keyboard.press("/")
        q = page.get_by_placeholder("输入页面名称…")
        await q.fill(lab.tag)
        await asyncio.sleep(0.35)
        empty = await page.locator(DIALOG).first.inner_text()
        await q.fill("已结束")
        await q.press("Enter")
        await asyncio.sleep(0.6)
        lab.record(
            "AUTH-05",
            空态反馈=bool(re.search("没有|无匹配|未找到|暂无|无结果", empty)),
            回车到历史="/staff/history" in page.url,
            焦点离开=not await q.is_visible(),
        )
    finally:
        await page.close()


async def accept(lab, a, x, keyboard=False):
    await send(a, x)
    if keyboard:
        hand = a.get_by_role("button", name=HAND).first
        await hand.focus()
        lab.opened[x] = await prefix(a)
        await a.keyboard.press("Enter")
        await asyncio.sleep(0.7)
    else:
        await queue(lab, a, x)
    pending = await waiting(a)
    await lab.pick(x)
    await lab.take(x)
    # Allow the guest socket to catch up without repeating the operator action.
    for _ in range(12):
        await asyncio.sleep(0.25)
        if await active(a):
            return pending
    raise RuntimeError("handoff")


async def keys(lab, a, x, pending):
    menu = a.locator("button:visible").first
    await menu.press("Enter")
    opened = await a.get_by_role("menuitemradio").count()
    await a.keyboard.press("Escape")
    await asyncio.sleep(0.25)
    returned = await menu.evaluate("e=>e===document.activeElement")
    for _ in range(30):
        await a.keyboard.press("Tab")
        if await field(a).evaluate("e=>e===document.activeElement"):
            break
    else:
        raise RuntimeError("keyboard path")
    visible = await field(a).evaluate("e=>e.matches(':focus-visible')&&e.offsetWidth>0")
    value = x + "-KEY"
    await a.keyboard.type(value)
    await a.keyboard.press("Enter")
    await asyncio.sleep(0.75)
    lab.record(
        "UX-01",
        键盘申请=pending,
        键盘发送=(await messages(lab.panel)).count(value) == 1,
        焦点可见=visible,
        关闭归焦=bool(opened) and returned,
    )


async def shortcuts(lab):
    page = lab.staff
    await page.keyboard.press("Escape")
    await page.locator("body").press("?")
    dialog = page.locator(DIALOG).first
    await dialog.wait_for()
    await page.keyboard.press("Escape")
    await dialog.wait_for(state="hidden")
    box = field(lab.panel)
    await box.fill("draft")
    await box.press_sequentially("/?")
    lab.record(
        "AUTH-07",
        帮助可关闭=not await dialog.is_visible(),
        字符保留=await box.input_value() == "draft/?",
        未误触=not await page.get_by_placeholder("输入页面名称…").is_visible() and not await dialog.is_visible(),
    )
    await box.fill("")


async def cancel(lab, a, x):
    page = lab.staff
    await lab.guard(x)
    box = field(lab.panel)
    draft = x + "-DRAFT"
    await box.fill(draft)
    await button(page, "转接").first.click()
    await button(page, "确认转接").first.wait_for()
    await page.keyboard.press("Escape")
    await asyncio.sleep(0.35)
    kept = await box.input_value() == draft
    await lab.guard(x)
    await button(page, "登记成交").first.click()
    await asyncio.sleep(0.35)
    prompt = await lab.panel.inner_text()
    await button(page, "取消").first.click()
    await asyncio.sleep(0.4)
    lab.record(
        "DESK-08",
        确认付款提示="支付" in prompt and bool(re.search("确认|核实", prompt)),
        取消未成交="尚未登记成交" in await lab.panel.inner_text(),
    )
    if "UX-04" in lab.spec["journey"]:
        b = await guest(lab.browser)
        y = x + "-other"
        try:
            await send(b, y)
            await queue(lab, b, y)
            await box.focus()
            await send(b, y + "-incoming")
            arrived = ledger(await messages(b), [y + "-incoming"]) and await waiting(b)
            lab.record(
                "UX-04",
                取消保留=kept and await box.input_value() == draft,
                未改变归属=await active(a) and x in await lab.panel.inner_text() and await waiting(b),
                焦点未变=await box.evaluate("e=>e===document.activeElement") if arrived else None,
            )
            await box.fill("")
            await lab.pick(y)
            await lab.take(y)
            await lab.end(y)
            await lab.pick(x)
        finally:
            await b.context.close()


async def templates(lab):
    page = lab.staff
    edit = button(page, "我的快捷回复").first
    await edit.click()
    area = page.locator(DIALOG).first.locator("textarea")
    await area.first.wait_for()
    values = "es=>es.map(e=>e.value)"
    before = await area.evaluate_all(values)
    add = button(page, "添加回复").first
    for i in range(len(before), 15):
        await add.click()
        await area.last.fill("test" + str(i))
    limit = await area.count() == 15 and (not await add.is_visible() or await add.is_disabled())
    await button(page, "取消").first.click()
    await edit.click()
    await area.first.wait_for()
    lab.record("QUICK-03", 十五条上限=limit, 取消还原=before == await area.evaluate_all(values))
    await button(page, "取消").first.click()


async def translate(lab, a, x):
    from app.services.eval.care_timing import fail_post

    text = x + " score is wrong"
    await send(a, text)
    line = lab.panel.locator("article").filter(has_text=text).last

    async def original_info():
        raw = await line.inner_text()
        return (raw.splitlines()[0], text in raw, re.findall(r"\d{1,2}:\d{2}", raw))

    before = await original_info()
    original = await messages(a)
    click = line.get_by_text("翻译", exact=True).first
    if lab.scope["controlled"] and "UX-03" in lab.spec["journey"]:
        async with fail_post(lab.staff, r"/translat") as hits:
            await click.click()
            retry = button(lab.staff, "重试翻译").first
            await retry.wait_for()
        if not hits:
            raise RuntimeError("translation not intercepted")
        await retry.click()
        await lab.say(x, x + "-continue")
    else:
        hits = []
        await click.click()
    collapse = line.get_by_text(re.compile("收起")).first
    await collapse.wait_for(timeout=14000)
    shown = await line.inner_text()
    hidden = "收起" not in await body(a) and (await messages(a))[: len(original)] == original
    await collapse.click()
    await asyncio.sleep(0.45)
    after = await line.inner_text()
    lab.record(
        "DESK-09",
        翻译可收起=shown != after and not await collapse.is_visible(),
        原始信息不变=before == await original_info() and text in after,
        访客无译文=hidden,
    )
    if hits:
        lab.record(
            "UX-03",
            翻译失败=True,
            重试成功=text in shown and shown != after,
            回复未阻断=x + "-continue" in await body(a),
            原文隔离=hidden and text in after,
        )


async def online(lab, a, x):
    key = await prefix(a)
    monitor = await asyncio.wait_for(lab.staff.context.new_page(), 10)
    monitor.set_default_timeout(6000)
    try:

        async def status():
            await monitor.goto(PORTAL + "staff/visitors/", wait_until="domcontentloaded")
            await monitor.locator("table").first.wait_for(timeout=4500)
            await asyncio.sleep(1)
            return "".join(await monitor.locator("tr").filter(has_text=key).all_inner_texts())

        if not await status():
            raise RuntimeError("visitor absent")
        await a.close()
        await asyncio.sleep(3.5)
        offline = not await status()
        again = await guest(lab.browser, a.context)
        resumed = await active(again) and "接待中" in await status()
        await lab.end(x)
        lab.record(
            "OPS-03", 关闭离线=offline, 重开接待=resumed, 结束在线=bool(re.search("机器人|自动问答", await status()))
        )
    finally:
        await monitor.close()


async def benefits(lab):
    a = await guest(lab.browser)
    try:
        await a.set_viewport_size({"width": 320, "height": 650})
        await send(a, lab.tag)
        await field(a).fill("draft")
        layouts = []
        for lang in ("English", "العربية", "简体中文"):
            await a.locator("button:visible").first.click()
            await a.get_by_role("menuitemradio", name=lang, exact=True).click()
            await asyncio.sleep(0.45)
            layouts.append(
                await a.evaluate("""()=>{
                const buttons=[...document.querySelectorAll('button')].filter(b=>b.offsetWidth);
            const b=buttons.at(-2);if(!b)return null; b.scrollIntoView({block:'center'});
            const r=b.getBoundingClientRect();
            return r.left>=0&&r.right<=innerWidth+1&&
            b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}""")
            )
        lab.record(
            "VIEW-05",
            多语言=len(layouts) == 3,
            权益不遮挡=all(layouts),
            历史草稿保留=lab.tag in await body(a) and await field(a).input_value() == "draft",
        )
    finally:
        await a.context.close()


async def drafts(lab):
    """A single DESK-05 retest needs two owned chats, not the entire history and boundary suite."""
    pages = []
    try:
        x, y = (lab.tag + "-draft" + k for k in "AB")
        for tag in (x, y):
            page = await guest(lab.browser)
            pages.append(page)
            await accept(lab, page, tag)
            await field(lab.panel).fill(tag + "-unsent")
        observations = []
        for tag in (x, y):
            await lab.pick(tag)
            observations.append(await field(lab.panel).input_value() == tag + "-unsent")
        lab.record("DESK-05", 甲草稿还原=observations[0], 乙草稿还原=observations[1])
    finally:
        if lab.opened:
            await lab.finish_guests()
        for page in pages:
            await page.context.close()


async def exercise(lab, user, password):
    from app.services.eval.care_timing import timed, rounds

    from app.services.eval.care_chat import guest_menu, arabic

    requested = set(lab.spec["journey"])
    if "OPEN-06" in requested:
        await lab.attempt("OPEN-06", lambda: guest_menu(lab, lab.tag + "-menu"))
    if "VIEW-03" in requested:
        await lab.attempt("VIEW-03", lambda: arabic(lab))
    if lab.scope.get("draft_only"):
        await lab.attempt("DESK-05", lambda: drafts(lab))
    if requested & {"AUTH-05", "AUTH-06"}:
        await lab.attempt("AUTH-05 AUTH-06", lambda: navigate(lab))
    if "VIEW-05" in requested:
        await lab.attempt("VIEW-05", lambda: benefits(lab))
    groups = [
        ("UX-01 AUTH-07 UX-04 DESK-08 QUICK-03 UX-03 DESK-09 OPS-03", "ui"),
        ("IM-01 NEXT-03 IM-02 FLOW-06 FLOW-05", "fault"),
        ("IM-07", "staff"),
        ("FLOW-04 HIST-01", "rounds"),
        ("IM-05", "limit"),
    ]
    for names, mode in groups:
        chosen = set(names.split()) & requested
        if not lab.scope["controlled"]:
            chosen -= FAULT
        if not chosen or lab.opened or lab.snapshot.get("unsafe"):
            continue
        ctx = await lab.browser.new_context(locale="zh-CN", viewport={"width": 390, "height": 844})
        x = lab.tag + "-" + mode
        try:
            a = await guest(lab.browser, ctx)
            if mode == "rounds":
                await rounds(lab, a, x, chosen)
                continue
            pending = await accept(lab, a, x, "UX-01" in chosen)
            if mode != "ui":
                await timed(lab, a, x, chosen, user, password)
                continue
            for ids, fn in [
                ("UX-01", partial(keys, lab, a, x, pending)),
                ("AUTH-07", partial(shortcuts, lab)),
                ("UX-04 DESK-08", partial(cancel, lab, a, x)),
                ("QUICK-03", partial(templates, lab)),
                ("UX-03 DESK-09", partial(translate, lab, a, x)),
                ("OPS-03", partial(online, lab, a, x)),
            ]:
                if chosen & set(ids.split()):
                    await lab.guard(x)
                    await lab.attempt(ids, fn)
                    await lab.staff.keyboard.press("Escape")
        except Exception as exc:
            from app.services.eval.care_journey import issue

            lab.missing(names, issue(exc), client=WEB)
        finally:
            if lab.opened:
                await lab.finish_guests()
            await ctx.close()
