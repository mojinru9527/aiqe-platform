"""Only the disposable match page sees the controlled Konfi and socket faults."""

import asyncio
import re
from urllib.parse import urljoin

from app.services.eval.care_events import count, observe, same
from app.services.eval.care_journey import HAND, field, messages, send, settled
from app.services.eval.care_live import CARE, ENTRY_LABEL, KONFI, MATCH, Monitor
from app.services.eval.care_members import frame, identity
from app.services.eval.care_scope import ENTRY, HOME


def configured(payload):
    if not isinstance(payload, dict):
        return None
    rows = payload.get("data")
    if not isinstance(rows, list):
        return None
    hits = [
        item
        for item in rows
        if isinstance(item, dict)
        and isinstance(item.get("link_url"), str)
        and urljoin(HOME + "/", item["link_url"]) == ENTRY
        and (item.get("enable_link") is True or item.get("enable_link") in ("1", "true"))
    ]
    return hits[0] if len(hits) == 1 else None


async def playing(page):
    video = page.locator("video:visible")
    if await video.count() != 1 or not MATCH.fullmatch(page.url):
        return False
    start = await video.evaluate("v=>v.currentTime")
    await asyncio.sleep(0.65)
    return await video.evaluate("(v,t)=>!v.paused&&v.readyState>=2&&v.currentTime>t", start)


def controls(page):
    return page.get_by_role("button", name=ENTRY_LABEL).or_(
        page.locator("a[href='/customer-service']:visible,a[href='" + ENTRY + "']:visible")
    )


async def variant(ctx, url, mode):
    page = await ctx.new_page()
    watch = Monitor(page)
    seen = []

    async def change(route):
        response = await route.fetch(max_redirects=0)
        if not response.ok:
            await route.fulfill(response=response)
            return
        data = await response.json()
        row = configured(data)
        if not row:
            await route.fulfill(response=response)
            return
        seen.append(1)
        if mode == "unavailable":
            await route.abort("timedout")
            return
        if mode == "off":
            value = row["enable_link"]
            row["enable_link"] = False if type(value) is bool else "0" if value == "1" else "false"
        elif mode == "empty":
            data["data"] = []
        await route.fulfill(response=response, json=data)

    try:
        await page.route(re.compile("^" + re.escape(KONFI) + r"(?:\?.*)?$"), change)
        await page.goto(url, wait_until="domcontentloaded")
        await asyncio.sleep(4)
        if not seen or page.url != url:
            raise LookupError("no bound support configuration")
        before = watch.live
        video = await playing(page)
        buttons = controls(page)
        n = await buttons.count()
        exact = False
        if mode == "on" and n == 1:
            if await buttons.get_attribute("href"):
                exact = urljoin(page.url, await buttons.get_attribute("href")) == ENTRY
            else:
                await buttons.click()
                await asyncio.sleep(2)
                f = frame(page)
                exact = bool(f and await field(f).is_visible())
        return n, exact, video and watch.live > before
    finally:
        await page.close()


async def configuration(lab, ctx, links, key):
    try:
        n, target, live = await variant(ctx, links[0], "on")
        if not live or not target or n != 1:
            raise LookupError("no positive control")
        if key == "LINK-01":
            off, _, l1 = await variant(ctx, links[0], "off")
            empty, _, l2 = await variant(ctx, links[0], "empty")
            if not (l1 and l2):
                raise LookupError("sample unavailable")
            observe(
                lab,
                key,
                dict(
                    开启唯一=count(n), 关闭隐藏=count(off, 0), 空配置隐藏=count(empty, 0), 目标准确=count(int(target))
                ),
                details={"modes": ["on", "off", "empty"], "live_match": True},
            )
        else:
            if len(links) < 2:
                raise LookupError("no second sample")
            broken, _, playing_now = await variant(ctx, links[0], "unavailable")
            restored, target, live = await variant(ctx, links[1], "on")
            observe(
                lab,
                key,
                dict(
                    配置异常降级=count(broken, 0) if broken == 0 else None,
                    直播持续=count(int(playing_now)) if live else None,
                    恢复无重复=count(restored) if target else None,
                ),
                details={"modes": ["on", "unavailable", "on"], "live_match": live, "distinct_matches": True},
            )
    except LookupError:
        lab.missing(key, "未能绑定唯一客服配置、正向入口及持续播放的赛事", "BLOCKED_RESOURCE")


async def opened(page):
    for _ in range(20):
        f = frame(page)
        if f and await field(f).is_visible():
            return f
        await asyncio.sleep(0.4)
    raise ValueError("no support frame")


async def match_flow(lab, key, links):
    if key == "HOST-01" and len(links) < 2:
        lab.missing(key, "缺第二场直播", "BLOCKED_RESOURCE")
        return
    ctx = await lab.browser.new_context(locale="en-US", viewport={"width": 1380, "height": 870})
    ctx.set_default_timeout(7000)
    failed = []
    restored_links = []
    blocked = True

    async def intercept(ws):
        if blocked:
            failed.append(1)
            await ws.close(code=1011, reason="Test5 isolated retry")
        else:
            server = ws.connect_to_server()
            state = {"observed": False, "closed": False}
            restored_links.append(state)

            def receive(raw):
                state["observed"] = True
                ws.send(raw)

            async def closed(code, reason):
                state["closed"] = True
                await ws.close(code=code, reason=reason)

            async def departed(code, reason):
                state["closed"] = True
                await server.close(code=code, reason=reason)

            ws.on_close(departed)
            server.on_close(closed)
            server.on_message(receive)

    page = await ctx.new_page()
    watch = Monitor(page)
    tag = lab.tag + "-" + key
    try:
        if key == "HOST-02":
            await page.route_web_socket(re.compile("^" + re.escape(CARE) + r"(?:\?.*)?$"), intercept)
        await page.goto(links[0], wait_until="domcontentloaded")
        await asyncio.sleep(3)
        if not await playing(page) or await controls(page).count() != 1:
            raise LookupError("missing match")
        base = watch.live
        await controls(page).click()
        if key == "HOST-02":
            for _ in range(20):
                if len(failed) >= 2:
                    break
                await asyncio.sleep(0.5)
            f = frame(page)
            retry = re.compile("重试|重连|retry|reconnect|offline|断开", re.I)
            hint = bool(f and await f.get_by_text(retry).count())
            sustained = await playing(page) and watch.live > base
            blocked = False
            if not failed:
                lab.missing(key, "未命中本页客服连接，无法验证恢复", "BLOCKED_RESOURCE")
                return
            if f:
                button = f.get_by_role("button", name=retry)
                if await button.count() == 1:
                    await button.click()
        f = await opened(page)
        hand = f.get_by_role("button", name=HAND)
        if not await hand.is_visible() or await field(f).input_value():
            raise ValueError("visitor busy")
        await send(f, tag)
        if tag not in await settled(lambda: messages(f), tag):
            raise ValueError("visitor not bound")
        lab.opened[tag] = ""
        await hand.click()
        await lab.pick(tag)
        await lab.guard(tag)
        if key == "HOST-02":
            observe(
                lab,
                key,
                dict(
                    失败可恢复=count(int(hint)),
                    直播持续=count(int(sustained)),
                    恢复单连接=same(
                        [len(restored_links), sum(s["observed"] and not s["closed"] for s in restored_links)], [1, 1]
                    )
                    if any(s["observed"] for s in restored_links)
                    else None,
                    留言唯一=same([(await messages(x)).count(tag) for x in (f, lab.panel)], [1, 1]),
                ),
                details={"failures": len(failed), "live_frames": watch.live - base, "playing": sustained},
            )
            return
        original = await identity(lab)
        if not original["uid"] or not original["source"] or original["logged"]:
            raise ValueError("unknown queue identity")
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.set_viewport_size({"width": 844, "height": 390})
        full = page.get_by_role("button", name=re.compile(r"^(full ?screen|全屏)$", re.I))
        await page.locator("video:visible").hover()
        await full.click()
        await page.wait_for_function("()=>!!document.fullscreenElement")
        await page.keyboard.press("Escape")
        await page.wait_for_function("()=>!document.fullscreenElement")
        await page.locator("video:visible").hover()
        await page.get_by_role("button", name=re.compile("^(pause|暂停)$", re.I)).click()
        await page.wait_for_function("()=>document.querySelector('video').paused")
        await page.get_by_role("button", name=re.compile("^(play|播放)$", re.I)).click()
        resumed = await playing(page)
        await page.goto(links[1], wait_until="domcontentloaded")
        await asyncio.sleep(3)
        if page.url != links[1] or not await playing(page):
            raise LookupError("second match not live")
        await controls(page).click()
        restored = await opened(page)
        await lab.pick(tag)
        await lab.guard(tag)
        current = await identity(lab)
        same_queue = (
            all(original[k] == current[k] for k in ("uid", "source")) and (await messages(lab.panel)).count(tag) == 1
        )
        observe(
            lab,
            key,
            dict(
                全屏退出=count(int(not await page.evaluate("()=>!!document.fullscreenElement"))),
                控制可用=count(int(resumed)),
                切场不重排=count(int(same_queue))
                if await lab.staff.get_by_role("button", name="接手会话").is_visible()
                else None,
                原咨询可恢复=count((await messages(restored)).count(tag)),
            ),
            details={"distinct_matches": True, "playing": resumed},
        )
    finally:
        if tag in lab.opened:
            await lab.finish_guests()
        await ctx.close()
