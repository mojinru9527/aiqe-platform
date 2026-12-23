"""Discover Test5 fixtures, then exercise only the requested isolated match flows."""

import asyncio
import re
from urllib.parse import urlsplit

from app.core.target_env import care_ws_url, config_api_url, realtime_host
from app.services.eval.care_events import count, observe, same
from app.services.eval.care_scope import HOME
from app.services.eval.care_routes import LIVE

CARE = care_ws_url()
SPORT = realtime_host()
KONFI = config_api_url()
MATCH = re.compile(re.escape(HOME) + r"/(?:football|basketball)/match-[a-zA-Z0-9%-]+/[a-zA-Z0-9]+/?")
ENTRY_LABEL = re.compile(r"^(?:online support|customer service|在线客服|联系客服)$", re.I)


class Monitor:
    def __init__(self, page):
        self.active = set()
        self.maximum = self.opens = self.live = self.config = 0
        page.on("websocket", self.socket)
        page.on("response", self.response)

    def response(self, response):
        if response.url.partition("?")[0] == KONFI and response.ok:
            self.config += 1

    def socket(self, ws):
        if ws.url.partition("?")[0] == CARE:

            def seen(_):
                if ws not in self.active:
                    self.active.add(ws)
                    self.maximum = max(self.maximum, len(self.active))

            self.opens += 1
            ws.on("framereceived", seen)
            ws.on("close", lambda *_: self.active.discard(ws))
        elif urlsplit(ws.url).netloc == SPORT:

            def tick(_):
                self.live += 1

            ws.on("framereceived", tick)


async def discovery(page):
    await page.goto(HOME + "/", wait_until="domcontentloaded")
    await page.locator("a[href*='/match-']").first.wait_for(state="attached", timeout=12000)
    rows = await page.locator("a[href*='/match-']").evaluate_all(
        """els=>els.map(e=>[e.href,!!e.closest('.grouped-match-item-live')])"""
    )
    return candidates(rows)


def candidates(rows):
    ranked = sorted(rows, key=lambda row: not row[1])
    return list(dict.fromkeys(url for url, _ in ranked if MATCH.fullmatch(url)))[:4]


async def probe(lab):
    selected = LIVE.intersection(lab.spec["journey"])
    if not selected:
        return
    from app.services.eval.care_match import configuration, match_flow, playing, controls as entries

    ctx = await lab.browser.new_context(locale="en-US", viewport={"width": 1380, "height": 870})
    ctx.set_default_timeout(7500)
    ctx.set_default_navigation_timeout(18000)
    try:
        page = await ctx.new_page()
        links = await discovery(page)
        samples_seen = []
        for url in links:
            await page.close()
            page = await ctx.new_page()
            watch = Monitor(page)
            await page.goto(url, wait_until="domcontentloaded")
            await asyncio.sleep(4)
            if not MATCH.fullmatch(page.url):
                continue
            video = page.locator("video:visible")
            has_video = await video.count() == 1
            running = has_video and await playing(page)
            controls = entries(page)
            n = await controls.count()
            samples_seen.append(
                dict(video=has_video, playing=running, entries=n, live_frames=watch.live, config_responses=watch.config)
            )
            lab.note(f"赛事样本 入口{n} 播放{int(running)} 直播帧{watch.live} 配置响应{watch.config}")
            if not running or not watch.live:
                continue
            samples = [url] + [v for v in links if v != url]
            if lab.scope.get("controlled"):
                for key in sorted(selected & {"LINK-01", "LINK-06"}):
                    await lab.attempt(key, lambda k=key, s=samples: configuration(lab, ctx, s, k))
            if n != 1:
                continue
            if lab.staff and lab.scope["smoke"]:
                for key in sorted(selected & {"HOST-01", "HOST-02"}):
                    if lab.opened or lab.snapshot.get("unsafe"):
                        return
                    if key == "HOST-02" and not lab.scope.get("controlled"):
                        continue
                    await lab.attempt(key, lambda k=key, s=samples: match_flow(lab, k, s))
            if "LINK-02" in selected and lab.scope["smoke"]:
                await lab.attempt("LINK-02", lambda p=page, c=controls, w=watch: lifecycle(lab, p, c, w))
            if lab.scope["smoke"] and lab.staff:
                for key in sorted(selected & {"LINK-03", "LINK-04", "HOST-06"}):
                    if lab.opened or lab.snapshot.get("unsafe"):
                        break
                    await lab.attempt(key, lambda k=key, u=url: conversation(lab, k, u))
            lab.missing(" ".join(sorted(selected)), "已定位可播放样本，仍缺该场景的独立业务证据")
            return
        lab.missing(
            " ".join(sorted(selected)),
            f"检查 {len(links)} 个 Test5 赛事样本，未同时观测播放、唯一入口与直播帧"
            f"（可见视频 {sum(s['video'] for s in samples_seen)}，播放 {sum(s['playing'] for s in samples_seen)}，"
            f"唯一入口 {sum(s['entries'] == 1 for s in samples_seen)}，"
            f"直播帧非空 {sum(s['live_frames'] > 0 for s in samples_seen)}，"
            f"配置有响应 {sum(s['config_responses'] > 0 for s in samples_seen)}）",
            "BLOCKED_RESOURCE",
        )
    finally:
        await ctx.close()


async def lifecycle(lab, page, controls, watch):
    from app.services.eval.care_members import frame

    before = watch.opens
    base = watch.live
    await controls.dblclick()
    await asyncio.sleep(2)
    f = frame(page)
    if not f:
        lab.missing("LINK-02", "连点后未发现可信的 Test5 客服窗口")
        return
    first = len(watch.active)
    first_peak = watch.maximum
    close = page.get_by_role("button", name=re.compile("^(Close|关闭)$", re.I))
    if await close.count() != 1:
        lab.missing("LINK-02", "未找到唯一收起入口")
        return
    await close.click()
    await asyncio.sleep(1)
    if await controls.count() != 1 or not MATCH.fullmatch(page.url):
        raise ValueError("ambiguous entry")
    await controls.click()
    await asyncio.sleep(3)
    observe(
        lab,
        "LINK-02",
        dict(
            点击前零连接=count(before, 0),
            连点不叠加=count(watch.maximum) if first == 1 or first_peak > 1 else None,
            重开单连接=count(len(watch.active)) if frame(page) else None,
            直播持续=count(int(watch.live > base)) if watch.live > base else None,
        ),
        details={
            "before": before,
            "peak": watch.maximum,
            "active": len(watch.active),
            "live_frames": watch.live - base,
        },
    )


async def conversation(lab, key, url):
    from app.services.eval.care_host_checks import inspect_card
    from app.services.eval.care_journey import HAND, field, ledger, messages, send, settled
    from app.services.eval.care_members import fixtures, frame, identity, login

    member = key == "LINK-04"
    accounts = fixtures(lab.es.project_id) if member else None
    if member and not (accounts and lab.scope["member_write"]):
        lab.missing(key, "缺专用测试会员及明确的主站会员授权", "BLOCKED_RESOURCE")
        return
    ctx = await lab.browser.new_context(locale="en-US", viewport={"width": 1380, "height": 870})
    ctx.set_default_timeout(8000)
    tag = lab.tag + "-" + key
    try:
        home = await ctx.new_page()
        if member:
            await home.goto(HOME + "/q/news", wait_until="domcontentloaded")
            await login(home, accounts[0])
        page = await ctx.new_page()
        watch = Monitor(page)
        await page.goto(url, wait_until="domcontentloaded")
        await asyncio.sleep(3)
        if not MATCH.fullmatch(page.url) or not watch.live:
            raise ValueError("not live")
        if not await page.locator("video:visible").evaluate("v=>!v.paused&&v.readyState>=2&&v.currentTime>0"):
            raise ValueError("video not playing")
        details = {"playing": True, "live_match": MATCH.fullmatch(page.url) is not None}
        controls = page.get_by_role("button", name=ENTRY_LABEL)
        before = watch.opens

        async def show():
            if not MATCH.fullmatch(page.url) or await controls.count() != 1:
                raise ValueError("ambiguous match")
            await controls.click()
            for _ in range(18):
                chat = frame(page)
                if chat and await field(chat).is_visible():
                    return chat
                await asyncio.sleep(0.5)
            raise ValueError("no live widget")

        chat = await show()
        hand = chat.get_by_role("button", name=HAND).first
        if not await hand.is_visible() or await field(chat).input_value():
            raise ValueError("busy")
        initial = await messages(chat)
        await send(chat, tag)
        if tag not in await settled(lambda: messages(chat), tag):
            raise ValueError("unbound member")
        lab.opened[tag] = ""
        await hand.click()
        await lab.pick(tag)
        await lab.take(tag)
        card = await identity(lab)
        await lab.guard(tag)
        if card["logged"] != member:
            raise ValueError("unexpected identity")
        reply = tag + "-reply"
        prior = watch.live
        await lab.say(tag, reply)
        rows = await settled(lambda: messages(chat), reply)
        desk = await messages(lab.panel)
        if key == "LINK-04":
            _, matched, _ = await inspect_card(lab, home, tag)
            observe(
                lab,
                key,
                dict(
                    会员映射=count(int(matched)) if matched else None,
                    双向隔离=same([[r.count(tag), r.count(reply)] for r in (desk, rows)], [[1, 1], [1, 1]]),
                    直播持续=count(int(watch.live > prior)) if watch.live > prior else None,
                ),
                details=details,
            )
        else:
            await page.get_by_role("button", name=re.compile("^(Close|关闭)$", re.I)).click()
            await asyncio.sleep(0.6)
            if frame(page) and await field(frame(page)).is_visible():
                raise ValueError("not collapsed")
            if key == "HOST-06":
                values = [tag + "-one", tag + "-two"]
                for value in values:
                    await lab.say(tag, value)
                await asyncio.sleep(1)
                badges = await page.locator(
                    "[class*=support] [class*=badge]:visible,[class*=care] [class*=unread]:visible"
                ).all_inner_texts()
                chat = await show()
                rows = await settled(lambda: messages(chat), values[-1])
                observe(
                    lab,
                    key,
                    dict(
                        收起两条=count(int(ledger(await messages(lab.panel), values))),
                        重开唯一=count(int(ledger(rows, values))),
                        未读同步=same(badges, ["2"]) if len(badges) == 1 and badges[0].isdigit() else None,
                        未预连=count(before, 0),
                    ),
                    details=details,
                )
            else:
                chat = await show()
                restored = await settled(lambda: messages(chat), reply)
                observe(
                    lab,
                    key,
                    dict(
                        匿名来源=count(int(not card["logged"])) if card["source"] and card["uid"] else None,
                        无需注册=count(int(ledger(desk, [tag, reply]))),
                        记录恢复=count(int(ledger(restored, [tag, reply]))),
                        无会员泄露=count(sum(value not in [*initial, tag, reply] for value in restored), 0)
                        if not initial and len(restored) == 2
                        else None,
                    ),
                    details=details,
                )
        await lab.end(tag)
    finally:
        if tag in lab.opened:
            await lab.finish_guests()
        await ctx.close()
