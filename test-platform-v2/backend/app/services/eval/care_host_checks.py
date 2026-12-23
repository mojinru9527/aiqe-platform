"""Independent Test5 host checks, with fresh browser storage for every role."""

import asyncio
from pathlib import Path
import re

from app.services.eval.care_journey import HAND, body, button, field, messages, send, prefix
from app.services.eval.care_members import HOME, ENTRY, fixtures, frame, identity, login, logout, open_chat
from app.services.eval.care_matrix import assess

GUEST = {"MC-09", "MC-12", "MC-20", "MC-21"}
ENGINE = {"MC-26", "MC-27"}


async def close(page):
    await button(page, "Close").first.click()
    await asyncio.sleep(0.65)
    if frame(page):
        raise RuntimeError("host did not detach chat")


async def host(lab, pw):
    chosen = set(lab.spec["journey"])
    if chosen & GUEST:
        for keys in ({"MC-09", "MC-12"}, {"MC-20", "MC-21"}):
            if chosen & keys:
                await lab.attempt(" ".join(sorted(keys)), lambda selected=keys: mobile_size(lab, selected))
    if chosen & ENGINE:
        if not Path(pw.webkit.executable_path).is_file():
            lab.missing("MC-26 MC-27", "缺少匹配的 Playwright WebKit 引擎", "BLOCKED_RESOURCE")
        else:
            await lab.attempt("MC-26 MC-27", lambda: webkit(lab, pw))


async def offline_retry(page):
    label = re.compile("Reconnect|Retry|Try again|重试|重新连接|重新加载", re.I)
    for _ in range(48):
        for scope in (page, frame(page)):
            if scope is None:
                continue
            retry = scope.get_by_role("button", name=label).first
            if await retry.is_visible():
                return retry
        await asyncio.sleep(0.25)
    return None


async def restored_login(page):
    # The support page has no account header. Check the original login surface.
    await page.goto(HOME + "/q/news", wait_until="domcontentloaded", timeout=25000)
    avatar = page.locator(".homeHeader-avatar:visible").first
    for _ in range(32):
        if await avatar.is_visible():
            return True
        await asyncio.sleep(0.25)
    signed_out = page.locator("button:visible").filter(has_text=re.compile("REGISTER", re.I)).first
    if await signed_out.is_visible():
        return False
    raise RuntimeError("WebKit 未能确认主站登录状态")


async def mobile_size(lab, selected):
    from app.services.eval.care_translate import switch

    context = await lab.browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    context.set_default_timeout(7500)
    context.set_default_navigation_timeout(25000)
    try:
        page = await context.new_page()
        await page.goto(ENTRY, wait_until="domcontentloaded")
        f = await open_chat(page)
        tag = lab.tag + "-reopen"
        if "MC-09" in selected:
            await send(f, tag)
            await close(page)
            f = await open_chat(page)
            lab.record("MC-09", 同访客=tag in await body(f), 恢复原文=(await messages(f)).count(tag) == 1)
        if "MC-12" in selected and "MC-12" in lab.spec["journey"]:
            await close(page)
            try:
                await context.set_offline(True)
                await button(page, "Online support").first.click()
                retry = await offline_retry(page)
                shown = retry is not None
            finally:
                await context.set_offline(False)
            if shown:
                await retry.click()
            elif await button(page, "Close").first.is_visible():
                await close(page)
            f = await open_chat(page)
            lab.record("MC-12", 断网重试=shown, 恢复不重不丢=(await messages(f)).count(tag) == 1)
        if "MC-20" not in selected:
            return
        sizes = []
        for w, h, language in [(839, 412, "Español"), (320, 480, "简体中文")]:
            await page.set_viewport_size({"width": w, "height": h})
            await switch(f, language)
            sizes.append(
                await f.evaluate("""()=>{
               const box=document.querySelector("textarea").getBoundingClientRect();
               return [innerWidth,innerHeight,document.documentElement.scrollWidth,
                  box.width>0&&box.top>=0&&box.bottom<=innerHeight+1&&
                  [...document.querySelectorAll('button')].some(b=>b.offsetWidth>0&&b.getBoundingClientRect().right<=innerWidth)]
            }""")
            )
        lab.record(
            "MC-20",
            横竖可达=all(m[3] for m in sizes),
            无横向溢出=all(m[0] >= m[2] for m in sizes),
            details={"sizes": sizes},
        )
        if "MC-21" in lab.spec["journey"]:
            before = await messages(f)
            await field(f).fill("   ")
            await field(f).press("Enter")
            await asyncio.sleep(0.7)
            lab.record("MC-21", 切换中文="人工客服" in await body(f), 空白未入历史=before == await messages(f))
    finally:
        await context.close()


async def webkit(lab, pw):
    browser = await pw.webkit.launch()
    try:
        context = await browser.new_context(**pw.devices["iPhone 13"])
        context.set_default_timeout(9500)
        try:
            page = await asyncio.wait_for(context.new_page(), timeout=22)
        except TimeoutError:
            lab.missing("MC-26 MC-27", "桌面 WebKit 页面进程未就绪，不代表 iOS 实机失败", "BLOCKED_RESOURCE")
            return
        await page.goto(ENTRY, wait_until="domcontentloaded", timeout=25000)
        chat = await open_chat(page)
        lab.record(
            "MC-26",
            WebKit输入可用=await field(chat).is_editable(),
            人工入口=await chat.get_by_role("button", name=HAND).first.is_visible(),
            details={"engine": "desktop WebKit", "real_device": False},
        )
        await context.close()
        if "MC-27" in lab.spec["journey"]:
            accounts = fixtures(lab.es.project_id)
            if not accounts:
                lab.missing("MC-27", "缺少隔离会员", "BLOCKED_RESOURCE")
                return
            desktop = await asyncio.wait_for(browser.new_page(viewport={"width": 1380, "height": 870}), timeout=22)
            desktop.set_default_timeout(8500)
            await desktop.goto(HOME + "/q/news", wait_until="domcontentloaded")
            await login(desktop, accounts[0])
            await desktop.goto(ENTRY, wait_until="domcontentloaded")
            f = await open_chat(desktop)
            tag = lab.tag + "-webkit"
            await send(f, tag)
            await desktop.reload(wait_until="domcontentloaded")
            f = await open_chat(desktop)
            unique = (await messages(f)).count(tag) == 1
            lab.record(
                "MC-27",
                WebKit登录=await restored_login(desktop),
                本人历史=unique,
                details={"engine": "desktop WebKit", "real_device": False},
            )
    finally:
        await browser.close()


async def inspect_card(role, home, tag):
    await role.guard(tag)
    info = await identity(role)
    photo = "e=>e.complete&&e.naturalWidth>0&&e.getBoundingClientRect().width>0?e.currentSrc:''"
    image = await home.locator("img.homeHeader-avatarImage").first.evaluate(photo)
    card = role.staff.locator("aside.user-info:visible img")
    shown = await card.first.evaluate(photo) if await card.count() else ""
    await home.locator("a.homeHeader-avatar").first.click()
    await asyncio.sleep(1.45)
    text = await body(home)
    names = await home.locator("input[type=text]:visible").evaluate_all("es=>es.map(e=>e.value)")
    matches = (
        info["logged"]
        and bool(info["uid"])
        and info["uid"] in text
        and bool(info["nick"])
        and (info["nick"] in text or info["nick"] in names)
    )
    return info, matches, bool(image) and image == shown


async def paired_members(lab, a, b):
    accounts = fixtures(lab.es.project_id)
    if not accounts:
        lab.missing("SEAT-14", "缺少两名专用会员", "BLOCKED_RESOURCE")
        return
    context = await lab.browser.new_context(viewport={"width": 1380, "height": 860})
    context.set_default_timeout(8500)
    context.set_default_navigation_timeout(25000)
    x, y = lab.tag + "-XA", lab.tag + "-YB"
    keys = {}
    try:
        home = await context.new_page()
        page = await context.new_page()

        async def connect(role, account, tag):
            await home.goto(HOME + "/q/news", wait_until="domcontentloaded")
            await login(home, account)
            await page.goto(ENTRY, wait_until="domcontentloaded")
            f = await open_chat(page)
            hand = f.get_by_role("button", name=HAND).first
            if not await hand.is_visible() or await field(f).input_value():
                raise ValueError("member is not idle")
            await send(f, tag)
            keys[tag] = await prefix(f)
            role.opened[tag] = ""
            await hand.click()
            await asyncio.sleep(1)
            await role.pick(tag)
            await role.take(tag)
            await asyncio.sleep(0.7)
            return f, await inspect_card(role, home, tag)

        one, (first, id1, pic1) = await connect(a, accounts[0], x)
        await field(one).fill(x + "-draft")
        await logout(home)
        two, (second, id2, pic2) = await connect(b, accounts[1], y)
        await a.say(x, x + "-late")
        await b.say(y, y + "-reply")
        await asyncio.sleep(0.7)
        private = (
            x not in await body(two) and x not in await field(two).input_value() and y + "-reply" in await messages(two)
        )
        other = await lab.browser.new_page(viewport={"width": 1380, "height": 860})
        other.set_default_timeout(9500)
        try:
            await other.goto(HOME + "/q/news", wait_until="domcontentloaded")
            await login(other, accounts[0])
            await other.goto(ENTRY, wait_until="domcontentloaded")
            restored = await open_chat(other)
            isolated = private and y not in await body(restored) and x + "-late" in await messages(restored)
            assess(
                lab,
                "SEAT-14",
                dict(
                    双向隔离=isolated,
                    双人身份=id1 and id2 and first["uid"] != second["uid"],
                    双头像=pic1 and pic2,
                    双归属=first["owner"] and second["owner"],
                ),
                details={"avatar_matches": [pic1, pic2], "identity_matches": [id1, id2]},
            )
            if "MC-14" in lab.spec["journey"]:
                await lab.attempt("MC-14", lambda: switch_cards(lab, x, y, first, second))
            if set(lab.spec["journey"]) & {"MC-16", "MC-23"}:
                await b.end(y)
                await asyncio.sleep(0.8)
                await lab.attempt("MC-16", lambda: closed_member(lab, b, y, keys[y], x, two))
                await a.end(x)
                await asyncio.sleep(0.8)
                await other.reload(wait_until="domcontentloaded")
                f = await open_chat(other)
                await lab.attempt("MC-23", lambda: closed_member(lab, a, x, keys[x], y, f, True))
        finally:
            await other.context.close()
    finally:
        for role in a, b:
            await role.finish_guests()
            if role.opened:
                lab.snapshot["unsafe"] = True
        await context.close()


async def switch_cards(lab, x, y, first, second):
    # A third, read-only desk observes the same pair without taking ownership.
    lab.opened[x] = lab.opened[y] = ""
    try:
        cards = []
        messages_ok = []
        inputs = []
        for key, avoid, who in ((x, y, first), (y, x, second), (x, y, first)):
            await lab.pick(key)
            info = await identity(lab)
            cards.append(
                bool(who["uid"]) and who["uid"] == info["uid"] and who["nick"] == info["nick"] and info["logged"]
            )
            messages_ok.append(avoid not in await lab.panel.inner_text())
            box = field(lab.panel)
            inputs.append(not await box.is_visible() or not await box.is_editable())
        lab.record(
            "MC-14",
            标识同步=all(cards) and first["uid"] != second["uid"],
            消息隔离=all(messages_ok),
            输入隔离=all(inputs),
        )
    finally:
        lab.opened.pop(x, None)
        lab.opened.pop(y, None)


async def closed_member(lab, role, tag, token, other, chat, first=False):
    from app.services.eval.care_archive import owned_history
    from app.services.eval.care_events import observe, count, series

    key = "MC-23" if first else "MC-16"
    hit = await owned_history(role, tag, token, role.operator)
    if not hit:
        lab.missing(key, "未找到与本轮标记和结束人一致的归档")
        return
    history = hit["words"]
    seq = [tag, tag + ("-late" if first else "-reply")]
    if first:
        observe(lab, key, dict(归档序列=series(history, seq), 刷新不丢=series(await messages(chat), seq)))
    else:
        own = project_owned(history, tag, other)
        observe(
            lab,
            key,
            dict(
                返回问答=count(await chat.get_by_role("button", name=HAND).count()),
                仅乙本轮=series(own, seq)
                if not any(other in v for v in own)
                else count(sum(other in v for v in own), 0),
            ),
        )


def project_owned(words, tag, other):
    return [v for v in words if v.startswith((tag, other))]
