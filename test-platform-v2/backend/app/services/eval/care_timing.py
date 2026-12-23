"""Faults scoped to a disposable Test5 visitor or the guarded operator page."""

import asyncio
import json
import re
from contextlib import asynccontextmanager

from app.services.eval.care import PORTAL
from app.services.eval.care_chat import active, archive, reload
from app.services.eval.care_journey import body, button, field, ledger, messages, prefix, send
from app.services.eval.care_retest import accept, DIALOG


@asynccontextmanager
async def fail_post(page, path):
    hit = []
    target = re.compile(path)

    async def stop(route):
        if not hit and route.request.method == "POST":
            hit.append(True)
            await route.abort("failed")
        else:
            await route.continue_()

    await page.route(target, stop)
    try:
        yield hit
    finally:
        await page.unroute(target, stop)


class Wire:
    def __init__(self):
        self.links = []
        self.held = []
        self.hold = False
        self.limit = ""
        self.revisions = []
        self.watched = ""
        self.delivery_revision = 0
        self.events = []

    def attach(self, ws):
        server = ws.connect_to_server()
        self.links.append((ws, server))

        def receive(raw):
            msg = json.loads(raw)
            kind = msg.get("type")
            self.events.append(kind)
            if isinstance(msg.get("revision"), int):
                self.revisions.append(msg["revision"])
                if self.watched and self.watched in json.dumps(msg, ensure_ascii=False):
                    self.delivery_revision = msg["revision"]
            if self.hold and kind == "chat.ack":
                self.held.append((ws, raw))
            else:
                ws.send(raw)

        def emit(raw):
            packet = json.loads(raw)
            if self.limit and packet.get("type") == "chat.send" and packet.get("text") == self.limit:
                self.limit = ""
                ws.send(
                    json.dumps(
                        dict(
                            type="chat.error",
                            status=429,
                            error="Please wait before sending another message",
                            client_id=packet["client_id"],
                            conversation_id=packet.get("conversation_id"),
                        )
                    )
                )
            else:
                server.send(raw)

        ws.on_message(emit)
        server.on_message(receive)

    async def cut(self):
        self.hold = False
        import inspect

        for sock in self.links[-1]:
            pending = sock.close(code=1001, reason="test reconnect")
            if inspect.isawaitable(pending):
                await pending


async def stale(lab, a, x, wire):
    pattern = re.compile(r"/api/chat(\?|$)")
    release = asyncio.Event()
    fulfilled = asyncio.Event()
    pending = asyncio.Event()
    revisions = []

    async def delay(route):
        if route.request.method != "GET" or pending.is_set():
            return await route.continue_()
        response = await route.fetch()
        doc = await response.json()
        if doc.get("messages") and isinstance(doc.get("revision"), int):
            revisions.append(doc["revision"])
            pending.set()
            await release.wait()
        await route.fulfill(response=response)
        if pending.is_set() and release.is_set():
            fulfilled.set()

    await a.route(pattern, delay)
    series = [x + "-old1", x + "-old2", x + "-new3"]
    try:
        await wire.cut()
        for line in series[:2]:
            await lab.say(x, line)
        await asyncio.wait_for(pending.wait(), 10)
        wire.revisions.clear()
        wire.watched = series[-1]
        await lab.say(x, series[-1])
        for _ in range(20):
            if wire.delivery_revision > revisions[0]:
                break
            await asyncio.sleep(0.15)
        newer = max(wire.revisions, default=0)
        # Some clients defer rendering until the historical GET returns. Distinguish
        # receipt of the tagged increment from the final visible message ledger.
        rendered = series[-1] in await body(a)
        triggered = wire.delivery_revision > revisions[0] or (newer > revisions[0] and rendered)
    finally:
        release.set()
        try:
            if pending.is_set():
                await asyncio.wait_for(fulfilled.wait(), 8)
        finally:
            await a.unroute(pattern, delay)
    await asyncio.sleep(2)
    await lab.guard(x)

    async def ordered(page):
        rows = await page.locator("article .chat-bubble").all_inner_texts()
        return [v for row in rows for v in series if v in row] == series and all(
            sum(row.count(v) for row in rows) == 1 for v in series
        )

    lab.record(
        "IM-02",
        旧快照晚到=triggered or None,
        顺序唯一=await ordered(a) and await ordered(lab.panel),
        仍接待=await active(a),
        details={
            "old": revisions[0],
            "new": newer,
            "delta": wire.delivery_revision,
            "rendered_before_release": rendered,
        },
    )


async def offline(lab, a, x, user, password):
    ctx = lab.staff.context
    lines = [x + "-staff1", x + "-staff2"]
    from playwright.async_api import Error as BrowserError

    await ctx.set_offline(True)
    try:
        try:
            await lab.staff.reload(wait_until="domcontentloaded", timeout=2500)
        except BrowserError as exc:
            if "ERR_INTERNET_DISCONNECTED" not in str(exc):
                raise
            lab.note("坐席断网，重载被拒绝")
        for line in lines:
            await send(a, line)
    finally:
        await ctx.set_offline(False)
    await lab.staff.goto(PORTAL + "staff/inbox/", wait_until="domcontentloaded")
    await asyncio.sleep(1)
    relog = await lab.staff.locator("input[type=password]").is_visible()
    if relog:
        await ctx.close()
        await lab.login(user, password)
    await lab.pick(x)
    own = await button(lab.staff, "结束接待").first.is_visible()
    if own:
        await lab.say(x, x + "-back")
    lab.record(
        "IM-07",
        坐席离线=ledger(await messages(a), lines),
        两条找回=ledger(await messages(lab.panel), lines),
        原归属=own,
        可回复=x + "-back" in await body(a),
        details={"relogin": relog},
    )


async def timed(lab, a, x, chosen, user, password):
    if "IM-07" in chosen:
        return await offline(lab, a, x, user, password)
    wire = Wire()
    await a.route_web_socket("**/api/ws/guest*", wire.attach)
    await reload(a)
    if not wire.links or not await active(a):
        raise RuntimeError("no instrumented channel")
    if "IM-05" in chosen:
        value = wire.limit = x + "-LIMIT"
        await send(a, value)
        limited = not wire.limit and value not in await messages(lab.panel)
        hint = bool(re.search("重试|频繁|分钟|稍后|wait", await body(a), re.I))
        draft = await field(a).input_value() == value
        if limited and draft:
            await asyncio.sleep(62)
            await field(a).press("Enter")
            await asyncio.sleep(1)
        lab.record(
            "IM-05",
            模拟限频=limited or None,
            提示可恢复=hint,
            文字保留=draft,
            仅送达一次=ledger(await messages(a), [value]) and ledger(await messages(lab.panel), [value]),
        )
        return
    if chosen & {"IM-01", "NEXT-03"}:
        value = x + "-lose"
        wire.hold = True
        await send(a, value)
        accepted = len(wire.held) == 1 and value in await messages(lab.panel)
        n = len(wire.links)
        await wire.cut()
        wire.held.clear()
        series = [x + "-offA", x + "-offB", x + "-joinC"]
        for text in series[:2]:
            await lab.say(x, text)
        for _ in range(40):
            if len(wire.links) > n:
                break
            await asyncio.sleep(0.25)
        await lab.say(x, series[-1])
        await asyncio.sleep(1.2)
        once = ledger(await messages(a), [value]) and ledger(await messages(lab.panel), [value])
        lab.record(
            "NEXT-03",
            在途断线=accepted or None,
            自动重连=len(wire.links) > n,
            补发和实时=ledger(await messages(a), series) and ledger(await messages(lab.panel), series),
            一次送达=once,
        )
        if "IM-01" in chosen and accepted:
            await send(a, value)
            lab.record(
                "IM-01",
                首次已收=accepted,
                断线丢回执=len(wire.links) > n,
                重连去重=once,
                新意图独立=ledger(await messages(a), [value, value])
                and ledger(await messages(lab.panel), [value, value]),
            )
    if "IM-02" in chosen:
        await lab.attempt("IM-02", lambda: stale(lab, a, x, wire))
    if "FLOW-06" in chosen:
        await lab.guard(x)
        async with fail_post(lab.staff, r"/status(\?|$)") as hit:
            await button(lab.staff, "结束接待").first.click()
            await asyncio.sleep(0.8)
            feedback = bool(re.search("失败|重试|错误|稍后|异常|网络", await body(lab.staff)))
        if not hit or not await active(a):
            return
        await lab.say(x, x + "-still")
        continued = x + "-still" in await body(a)
    if "FLOW-05" in chosen:
        wire.hold = True
        value = x + "-late"
        await send(a, value)
        seen = value in await messages(lab.panel)
        key = await prefix(a)
    await lab.end(x)
    ended = not await active(a)
    if "FLOW-06" in chosen:
        lab.record(
            "FLOW-06", 结束失败=bool(hit), 反馈可见=feedback, 归属可继续=continued, 仅结束一次=ended and len(hit) == 1
        )
    if "FLOW-05" in chosen:
        for socket, raw in wire.held:
            socket.send(raw)
        await asyncio.sleep(0.85)
        lab.record(
            "FLOW-05",
            确已受理=seen,
            结束后回执=(ended and len(wire.held) == 1) or None,
            旧轮唯一=ledger(await messages(a), [value]) and ledger(await archive(lab, key), [value]),
            状态未回退=not await active(a),
        )


async def rounds(lab, a, x, chosen):
    wire = Wire()
    await a.route_web_socket("**/api/ws/guest*", wire.attach)
    await reload(a)
    turns = []
    races = []
    for i in range(4):
        tag = x + str(i)
        await accept(lab, a, tag)
        reply = tag + "-reply"
        await lab.say(tag, reply)
        turn = [tag, reply]
        if i and "FLOW-04" in chosen:
            tail = tag + "-tail"
            await field(a).fill(tail)
            await lab.guard(tag)
            wire.events.clear()
            await asyncio.gather(field(a).press("Enter"), lab.end(tag))
            await asyncio.sleep(0.6)
            saved = await archive(lab, await prefix(a))
            ack = "chat.ack" in wire.events
            races.append((ack, tail in saved, (await messages(a)).count(tail)))
            if tail in saved:
                turn.append(tail)
        else:
            await lab.end(tag)
        turns.append(turn)
    if races:
        lab.record(
            "FLOW-04",
            并发触发=len(races) == 3,
            归属可核=all(ack and saved for ack, saved, _ in races) or None,
            消息唯一=all(n == 1 for _, _, n in races),
            details={"races": races},
        )
    if "HIST-01" not in chosen:
        return
    page = await lab.staff.context.new_page()
    page.set_default_timeout(4800)
    try:
        await page.goto(PORTAL + "staff/history/", wait_until="domcontentloaded")
        rows = page.locator("tr").filter(has_text=await prefix(a))
        await rows.first.wait_for()

        async def authors(loc):
            return await loc.locator("article").evaluate_all(
                r"""es=>es.map(e=>[e.innerText.split('\n')[0],!!e.querySelector('time')||/\d+:\d+/.test(e.innerText)])"""
            )

        visitor = await messages(a)
        who = await authors(a)
        order = ledger(visitor, [m for turn in turns for m in turn])
        same = times = True
        count = await rows.count()
        for i in range(min(count, 4)):
            await rows.nth(i).get_by_text("查看记录").click()
            await asyncio.sleep(0.65)
            panel = page.locator(DIALOG).first
            saved = await messages(panel)
            labels = await authors(panel)
            order &= [m for m in saved if x in m] == turns[3 - i]
            for m, (author, stamp) in zip(saved, labels, strict=True):
                if x in m:
                    same &= m in visitor and ("你" if author == "访客" else author) == who[visitor.index(m)][0]
                    times &= stamp
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.25)
        lab.record(
            "HIST-01",
            多轮分界=count == 4,
            作者对账=same,
            顺序次数=order,
            时间可见=times or None,
            details={"rounds": count},
        )
    finally:
        await page.close()
