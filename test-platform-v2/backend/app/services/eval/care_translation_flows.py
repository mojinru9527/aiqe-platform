"""Multi-conversation, account-switch and stale-preview translation exercises."""

import asyncio
import re

from app.services.eval.care_chat import safe_archive
from app.services.eval.care_journey import HAND, body, button, field, guest, messages, send
from app.services.eval.care_languages import language
from app.services.eval.care_matrix import assess
from app.services.eval.care_members import ENTRY, HOME, fixtures, identity, login, logout, open_chat
from app.services.eval.care_retest import accept
from app.services.eval.care_translate import PAIRS, switch

FLOWS = ("TR-21", "TR-22", "TR-24", "TR-25", "TR-28", "TR-30", "TR-31")


async def translate(lab, tag, word):
    await lab.guard(tag)
    line = lab.panel.locator("article").filter(has_text=word).last
    await line.get_by_text("翻译", exact=True).first.click()
    await line.get_by_text("收起译文", exact=True).wait_for(timeout=35000)
    return await line.locator(".chat-bubble p").nth(1).inner_text()


async def preview(lab, tag, draft, target):
    await lab.guard(tag)
    await language(lab.panel, target)
    await field(lab.panel).fill(draft)
    if await field(lab.panel).input_value() != draft:
        raise ValueError("draft changed")
    await button(lab.panel, "翻译回复").first.click()
    await button(lab.panel, "发送译文").first.wait_for(timeout=35000)
    return await field(lab.panel).input_value()


async def confirm(lab, tag, text):
    await lab.guard(tag)
    if not text or text != await field(lab.panel).input_value() or re.search(r"[\u4e00-\u9fff]", text):
        raise ValueError("ambiguous preview")
    await button(lab.panel, "发送译文").first.click()
    await asyncio.sleep(1.3)


async def parallel_chat(lab, key, opened):
    words = (
        ["試合の映像が出ません。音は聞こえます。", "有声音但没画面"]
        if key == "TR-21"
        else [PAIRS[k][2] for k in ("TR-02", "TR-04", "TR-14")]
    )
    tags = []
    for i, word in enumerate(words):
        page = await guest(lab.browser)
        opened.append(page.context)
        tag = lab.tag + f"-{key}-{i}"
        tags.append((tag, page))
        await accept(lab, page, tag)
        await send(page, word)
    if key == "TR-21":
        tag, page = tags[0]
        await lab.pick(tag)
        zh = await translate(lab, tag, words[0])
        await lab.panel.locator("button:visible").filter(has_text="自动识别").first.click()
        offered = await button(lab.panel, "日语").first.is_visible()
        await lab.staff.keyboard.press("Escape")
        tag, other = tags[1]
        await lab.pick(tag)
        await language(lab.panel, "简体中文")
        reply = "请切换线路。"
        await lab.say(tag, reply)
        return dict(
            日语不冒充=reply not in await messages(page), 中文对照=(await messages(other)).count(reply) == 1
        ), dict(source=words, incoming=zh, japanese_offered=offered)
    zh_rows = {}
    outputs = {}
    for i in (2, 0, 1):
        tag, page = tags[i]
        await lab.pick(tag)
        zh_rows[i] = await translate(lab, tag, words[i])
    for i in (1, 2, 0):
        tag, page = tags[i]
        await lab.pick(tag)
        if await field(lab.panel).input_value():
            return dict(三语隔离=False), {}
        draft = PAIRS[("TR-02", "TR-04", "TR-14")[i]][4]
        outputs[i] = await preview(lab, tag, draft, ("英语", "阿拉伯语", "巴西葡萄牙语")[i])
        await confirm(lab, tag, outputs[i])
    receipts = []
    for i, (_, page) in enumerate(tags):
        rows = await messages(page)
        receipts.append(words[i] in rows and rows[rows.index(words[i]) :] == [words[i], outputs[i]])
    return dict(
        三方订单对应=all(ref in zh_rows[i] for i, ref in enumerate(("EN-041", "AR-204", "BR-018"))),
        三语隔离=all(receipts),
    ), dict(
        source=words,
        draft=[PAIRS[k][4] for k in ("TR-02", "TR-04", "TR-14")],
        incoming=[zh_rows[i] for i in range(3)],
        previews=[outputs[i] for i in range(3)],
    )


async def member_flow(lab, key, tag, context):
    accounts = fixtures(lab.es.project_id)
    if not accounts:
        lab.missing(key, "缺少两名隔离会员", "BLOCKED_RESOURCE")
        return None
    home = await context.new_page()
    # The login menu differs in a narrow guest viewport. Keep the conversation viewport unchanged.
    await home.set_viewport_size({"width": 1380, "height": 870})
    await home.goto(HOME + "/q/news", wait_until="domcontentloaded")
    merging = key == "TR-24"
    if not merging:
        await login(home, accounts[0])
    page = await context.new_page()
    await page.goto(ENTRY, wait_until="domcontentloaded")
    f = await open_chat(page)
    hand = f.get_by_role("button", name=HAND).first
    if not await hand.is_visible() or await field(f).input_value():
        raise ValueError("busy")
    await send(f, tag)
    lab.opened[tag] = ""
    await hand.click()
    await asyncio.sleep(1)
    await lab.pick(tag)
    await lab.take(tag)
    _, _, word, _, draft, _, _ = PAIRS["TR-04" if merging else "TR-08"]
    await send(f, word)
    if not merging:
        await page.close()
    incoming = await translate(lab, tag, word)
    if merging:
        await login(home, accounts[0])
        f = await open_chat(page)
        if not (await identity(lab))["logged"] or tag not in await body(f):
            raise ValueError("membership")
    out = await preview(lab, tag, draft, "阿拉伯语" if merging else "孟加拉语")
    await confirm(lab, tag, out)
    proof = {"source": word, "draft": draft, "incoming": incoming, "preview": out}
    if merging:
        rows = await messages(f)
        once = (
            tag in rows
            and rows[rows.index(tag) :].count(word) == rows[rows.index(tag) :].count(out) == 1
            and incoming not in rows
        )
        await logout(home)
        await login(home, accounts[1])
        f = await open_chat(page)
        private = await body(f)
        isolated = not any(s in private for s in (tag, word, out, incoming))
        await logout(home)
        await login(home, accounts[0])
        rows = await messages(await open_chat(page))
        return dict(
            匿名继承=once, 换号隔离=isolated, 返回无泄露=tag in rows and out in rows and incoming not in rows
        ), proof
    from app.services.eval.care_archive import owned_history
    from app.services.eval.care_journey import settled

    other = await lab.browser.new_context(viewport={"width": 390, "height": 844})
    other.set_default_timeout(10000)
    try:
        other_home = await other.new_page()
        await other_home.goto(HOME + "/q/news", wait_until="domcontentloaded")
        await login(other_home, accounts[0])
        second = await other.new_page()
        await second.goto(ENTRY, wait_until="domcontentloaded")
        restored = await open_chat(second)
        before = await settled(lambda: messages(restored), out)
        await switch(restored, "English")
        await second.reload(wait_until="domcontentloaded")
        restored = await open_chat(second)
        rows = await settled(lambda: messages(restored), out)

        def once(items):
            return tag in items and items[items.index(tag) :].count(out) == 1 and incoming not in items

        await lab.end(tag)
        archive = None
        try:
            archive = await owned_history(lab, tag, operator=lab.operator)
        except Exception:
            lab.note("翻译归档缺失")
        proof.update(second_context=True, real_device=False, delivered=before.count(out), reloaded=rows.count(out))
        return dict(
            离线恢复=once(before),
            跨端实收=once(rows) and other != context,
            归档一致=archive["words"].count(out) == 1 if archive else None,
        ), proof
    finally:
        await other.close()


async def stale(lab, tag, page):
    first = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def delay(route):
        response = await route.fetch()
        first.set()
        await asyncio.wait_for(release.wait(), timeout=22)
        await route.fulfill(response=response)
        finished.set()

    pattern = re.compile("/translat")
    await language(lab.panel, "英语")
    box = field(lab.panel)
    await box.fill("请确认第一笔。")
    await lab.staff.route(pattern, delay, times=1)
    try:
        await button(lab.panel, "翻译回复").first.click()
        await asyncio.wait_for(first.wait(), timeout=16)
        if not await box.is_editable():
            return dict(旧预览迟到=None), dict(locked=True)
        new = await preview(lab, tag, "请确认第二笔，不要重复付款。", "英语")
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=4)
        await asyncio.sleep(0.7)
        same = new == await field(lab.panel).input_value()
        if not same:
            return dict(旧预览迟到=True, 仅最新实收=False), dict(stale_preview=True)
        await confirm(lab, tag, new)
        rows = await messages(page)
        valid = bool(re.search("second|2nd", new, re.I) and re.search("not|don.t", new, re.I))
        token = lab.opened[tag]
        await lab.end(tag)
        archive = await safe_archive(lab, token, "TR-28")
        return dict(
            旧预览迟到=True,
            仅最新实收=valid and rows.count(new) == 1,
            归档一致=archive.count(new) == 1 if archive else None,
        ), dict(draft="请确认第二笔，不要重复付款。", preview=new)
    finally:
        release.set()
        await lab.staff.unroute(pattern, delay)


async def edge(lab, key, tag, page):
    await accept(lab, page, tag)
    if key == "TR-28":
        return await stale(lab, tag, page)
    if key == "TR-31":
        from app.services.eval.care_journey import settled

        source = PAIRS["TR-15"][2]
        await send(page, source)
        if source not in await settled(lambda: messages(lab.panel), source):
            raise ValueError("missing member question")
        await lab.guard(tag)
        await asyncio.sleep(0.85)
        template = "请告诉我手机型号。"
        from app.services.eval.care_templates import options_for

        option = await options_for(lab, tag, template)
        if not option:
            lab.missing(key, "无指定个人模板，未修改共享模板", "BLOCKED_RESOURCE")
            return None
        await option.click()
        if await field(lab.panel).input_value() != template:
            raise ValueError("unexpected inserted template")
        draft = template + "请尝试换一条直播线路。"
        before = await messages(page)
        await preview(lab, tag, draft, "巴西葡萄牙语")
        await button(lab.panel, "取消").last.click()
        unchanged = before == await messages(page)
        final = await preview(lab, tag, draft, "欧洲葡萄牙语")
        await confirm(lab, tag, final)
        restored = await options_for(lab, tag, template)
        return dict(
            取消未发=unchanged, 欧葡实收=(await messages(page)).count(final) == 1, 模板未改=True if restored else None
        ), dict(draft=draft, preview=final, delivered=(await messages(page)).count(final))
    text = "请核实订单。" * 332 + "请勿重复付款。"
    rows = []
    await language(lab.panel, "西班牙语")
    bounds = []
    translations = []
    receipts = []
    for i in range(3):
        value = text + "好" * i
        box = field(lab.panel)
        await box.fill(value)
        actual = await box.input_value()
        rows.append((len(value), len(actual)))
        if i == 2:
            warning = bool(re.search("过长|超出|上限|最多", await lab.panel.inner_text()))
            return dict(
                超限未截断=warning or (actual == value and await button(lab.panel, "翻译回复").first.is_disabled()),
                尾句完整或明确拒绝=all(bounds) if None not in bounds else None,
            ), dict(lengths=rows, translation_lengths=translations, receipts=receipts)
        if value != actual:
            return dict(尾句完整或明确拒绝=False), dict(lengths=rows)
        await lab.guard(tag)
        await button(lab.panel, "翻译回复").first.click()
        ready = button(lab.panel, "发送译文").first
        for _ in range(38):
            await asyncio.sleep(0.45)
            if await ready.is_visible() or re.search("失败|重试|过长", await lab.panel.inner_text()):
                break
        draft = await box.input_value()
        if await ready.is_visible():
            length = len(draft.encode("utf-16-le")) // 2
            translations.append(length)
            denial = bool(re.search(r"\bno\b.{0,50}(?:pag|duplic|repet)", draft[-140:], re.I))
            before = await messages(page)
            if length <= 2000 and draft and draft != value and not re.search(r"[\u4e00-\u9fff]", draft):
                await confirm(lab, tag, draft)
                await asyncio.sleep(1.4)
                after = await messages(page)
                delivered = after == [*before, draft]
                receipts.append(dict(tail=draft[-140:], delivered=delivered, length=length))
                bounds.append(denial and delivered)
            else:
                warned = bool(re.search("过长|超限|超过|最多", await lab.panel.inner_text()))
                await button(lab.panel, "取消").last.click()
                retained = await box.input_value() == value
                receipts.append(
                    dict(tail=draft[-140:], delivered=False, length=length, warning=warned, retained=retained)
                )
                bounds.append(warned and retained and before == await messages(page))
        else:
            bounds.append(
                True if value == draft and re.search("过长|超限|超过", await lab.panel.inner_text()) else None
            )
            translations.append(None)
            receipts.append(dict(retained=value == draft, warning=bounds[-1]))
            dismiss = button(lab.panel, "取消").last
            if await dismiss.is_visible():
                await dismiss.click()
    raise ValueError("missing boundary")


async def exercise(lab, key):
    opened = []
    tag = lab.tag + "-" + key
    try:
        if key in {"TR-21", "TR-22"}:
            result = await parallel_chat(lab, key, opened)
        elif key in {"TR-24", "TR-25"}:
            ctx = await lab.browser.new_context(viewport={"width": 1380, "height": 860})
            opened.append(ctx)
            ctx.set_default_timeout(8200)
            ctx.set_default_navigation_timeout(25000)
            result = await member_flow(lab, key, tag, ctx)
        else:
            page = await guest(lab.browser)
            opened.append(page.context)
            result = await edge(lab, key, tag, page)
        if result:
            facts, details = result
            category = "CAPABILITY_GAP" if None in facts.values() else "NEEDS_REVIEW"
            assess(
                lab,
                key,
                facts,
                details,
                "设备、归档或边界观测不完整" if category == "CAPABILITY_GAP" else "待双语复核",
                category,
            )
    finally:
        for ctx in opened:
            await ctx.close()
