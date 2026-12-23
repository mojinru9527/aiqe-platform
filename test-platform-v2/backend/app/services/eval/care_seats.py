"""Two independent pre-provisioned test seats. The runner never creates or edits accounts."""

import asyncio
import os
import re
from app.services.eval.care_journey import Lab, guest, send, messages, field, button, issue
from app.services.eval.care_chat import queue, active
from app.services.eval.care import PORTAL
from app.services.eval.care_retest import DIALOG

from app.services.eval import care_routes

MEMBERS = {"SEAT-14", "MC-14", "MC-16", "MC-23"}
KEYS = "NEXT-01 NEXT-02 SEAT-04 ARC-03 RBA-02 RBA-04 TR-23 " + " ".join(sorted(MEMBERS | care_routes.SEATS))


async def history(lab, key, tag, winner, recipient):
    from app.services.eval.care_journey import ledger

    page = await lab.staff.context.new_page()
    page.set_default_timeout(6500)
    try:
        await page.goto(PORTAL + "staff/history/", wait_until="domcontentloaded")
        rows = page.locator("tbody tr").filter(has_text=key)
        await rows.first.wait_for()
        count = await rows.count()
        ender = recipient or winner
        ended = ender.lower() in (await rows.first.inner_text()).lower()
        await rows.first.get_by_text("查看记录").click()
        await page.locator("article").first.wait_for()
        await asyncio.sleep(0.65)
        words = await messages(page)
        if tag + "-winner" not in words:
            raise ValueError("unbound archive")
        if recipient:
            authors = []
            for suffix, name in [("-winner", winner), ("-next", recipient)]:
                line = page.locator("article").filter(has_text=tag + suffix).first
                authors.append(name.lower() in (await line.inner_text()).lower())
            lab.record(
                "ARC-03",
                结束人正确=ended,
                双作者可追溯=all(authors),
                原文顺序=ledger(words, [tag + "-winner", tag + "-during", tag + "-next"]),
                单轮=count == 1,
                details={"authors_matched": authors, "archive_rows": count},
            )
        return count == 1 and words.count(tag + "-winner") == 1
    finally:
        await page.close()


async def can_reply(role):
    box = field(role.panel)
    return await box.is_visible() and await box.is_editable()


async def mine(role, key):
    tab = role.staff.get_by_text(re.compile(r"^我的(?:接待)?\s*\d*$")).first
    await tab.click()
    await asyncio.sleep(0.5)
    return await role.staff.get_by_text(key, exact=True).evaluate_all(
        "es=>es.filter(e=>!e.closest('.agent-chat,aside.user-info')).length"
    )


async def seats(lab, *, selected=None):
    chosen = set(lab.spec["journey"]) & (set(KEYS.split()) | {"TR-31"})
    if selected is not None:
        chosen.intersection_update(selected)
    if not chosen or not lab.scope["smoke"]:
        return
    suffix = str(lab.es.project_id)
    accounts = [
        (os.getenv(f"QA_CARE_{k}_USER_{suffix}", ""), os.getenv(f"QA_CARE_{k}_PASSWORD_{suffix}", ""))
        for k in ("A", "B")
    ]
    if not all(u and p for u, p in accounts) or len({a[0].lower() for a in accounts}) != 2:
        lab.missing(" ".join(sorted(chosen)), "缺少两个独立隔离坐席", "BLOCKED_RESOURCE")
        return
    actors = []
    try:
        for name, pwd in accounts:
            role = Lab(lab.es, {"care": {"scope": {"extended": False}, "journey": []}, "requested_clients": []}, {})
            role.tag = lab.tag
            role.browser = lab.browser
            actors.append(role)
            await role.login(name, pwd)
        a, b = actors
        menus = [await r.staff.locator("aside.staff-sidebar a:visible").all_inner_texts() for r in actors]
        lab.record(
            "RBA-02",
            四菜单可用=all(
                all(any(k in t for t in menu) for k in ("在线访客", "会话", "已结束会话", "数据统计")) for menu in menus
            ),
            无管理入口=not any(k in t for menu in menus for t in menu for k in ("账号管理", "运营设置")),
        )
        if chosen & MEMBERS and lab.scope.get("member_write"):
            from app.services.eval.care_host_checks import paired_members

            await lab.attempt(" ".join(sorted(MEMBERS)), lambda: paired_members(lab, a, b))
        if "TR-23" in chosen and not lab.snapshot.get("unsafe") and not (a.opened or b.opened):
            await lab.attempt("TR-23", lambda: delayed_translation(lab, a, b, accounts[1][0]))
        additional = care_routes.SEATS | {"TR-31"}
        if chosen & additional and not lab.snapshot.get("unsafe") and not (a.opened or b.opened):
            from app.services.eval.care_actors import experiments

            await experiments(lab, a, b, chosen, accounts)
        if chosen <= (MEMBERS | additional | {"RBA-02", "TR-23"}) or lab.snapshot.get("unsafe") or a.opened or b.opened:
            return
        x = lab.tag + "-seats"
        visitor = await guest(lab.browser)
        await send(visitor, x)
        key = await queue(lab, visitor, x)
        for role in actors:
            role.opened[x] = key
        await asyncio.gather(a.pick(x), b.pick(x))
        await asyncio.gather(a.guard(x), b.guard(x))
        controls = [button(r.staff, "接手会话").first for r in actors]
        if not all([await btn.is_enabled() for btn in controls]):
            raise ValueError("cannot compete")
        clicks = await asyncio.gather(*(btn.click(timeout=2000) for btn in controls), return_exceptions=True)
        raced = True if all(v is None for v in clicks) else None
        await asyncio.sleep(1)
        owners = [r for r in actors if await button(r.staff, "结束接待").first.is_visible()]
        if len(owners) != 1:
            lab.record("NEXT-01", 同时抢接=raced, 唯一归属=False, 独占回复=None)
            return
        owner = owners[0]
        other = b if owner is a else a
        other.opened.clear()
        await owner.say(x, x + "-winner")
        winner = accounts[actors.index(owner)][0]
        recipient = None
        occupied = await active(visitor)
        exclusive = (await messages(visitor)).count(x + "-winner") == 1 and not await can_reply(other)
        denied = not any(
            [
                await button(other.staff, n).first.is_visible() and await button(other.staff, n).first.is_enabled()
                for n in ("结束接待", "转接", "登记成交")
            ]
        )
        labelled = bool(
            re.search(
                r"已被|他人|其他客服|正在接待|只读|已接手|" + re.escape(winner), await other.panel.inner_text(), re.I
            )
        )
        lab.record(
            "RBA-04", 归属不变=await button(owner.staff, "结束接待").first.is_visible(), 非本人无权=exclusive and denied
        )
        if chosen & {"NEXT-02", "SEAT-04", "ARC-03"}:
            recipient = accounts[actors.index(other)][0]
            baseline = await visitor.locator("body").inner_text()
            previous = owner.staff
            owner.staff = await previous.context.new_page()
            owner.staff.set_default_timeout(4800)
            await owner.staff.goto(PORTAL + "staff/inbox/", wait_until="domcontentloaded")
            await owner.pick(x)
            old = previous.locator("section.agent-chat:visible").first
            await field(old).fill(x + "-old")
            confirm = await transfer_button(lab, owner, x, recipient)
            await asyncio.gather(confirm.click(), send(visitor, x + "-during"))
            await asyncio.sleep(1)
            lab.note("已提交转接与来信")
            other.opened[x] = key
            await other.pick(x)
            await other.guard(x)
            if not await button(other.staff, "结束接待").first.is_visible():
                raise RuntimeError("transfer not confirmed")
            owner.opened.clear()
            await other.say(x, x + "-next")
            delivered = (await messages(visitor)).count(x + "-next") == 1
            current = await visitor.locator("body").inner_text()
            visible = any(current.count(w) > baseline.count(w) for w in ("转接", "转交", "更换客服", recipient))
            real = not await button(owner.staff, "结束接待").first.is_visible()
            during = (await messages(other.panel)).count(x + "-during") == 1
            lost = not await can_reply(owner)
            if await field(old).is_visible() and await field(old).is_editable() and x in await old.inner_text():
                if await field(old).input_value() == x + "-old":
                    await field(old).press("Enter")
                    await asyncio.sleep(0.9)
            stale_safe = x + "-old" not in await messages(visitor) and x + "-old" not in await messages(other.panel)
            lab.record(
                "NEXT-02",
                真实转接=real,
                来信一次=during,
                乙接手回复=delivered,
                访客可辨=visible,
                甲失去回复权=lost and stale_safe,
            )

            async def membership():
                before, after = await asyncio.gather(mine(owner, key), mine(other, key))
                lab.record(
                    "SEAT-04", 旧页禁止发送=stale_safe, 新坐席有效=delivered, 原人移出=before == 0, 新人唯一=after == 1
                )

            await lab.attempt("SEAT-04", membership)
            await other.pick(x)
            owner = other
        await owner.end(x)
        lab.opened.pop(x)
        await visitor.context.close()
        from app.services.eval.care_matrix import assess

        archived = None
        try:
            archived = await history(lab, key, x, winner, recipient)
        except Exception as exc:
            lab.missing("ARC-03", issue(exc))
        assess(
            lab,
            "NEXT-01",
            dict(同时抢接=raced, 唯一归属=occupied, 独占回复=exclusive, 失败方明确=labelled, 单轮归档=archived),
        )
    except Exception as exc:
        lab.missing(" ".join(sorted(chosen)), issue(exc))
    finally:
        for role in actors:
            outstanding = list(role.opened)
            try:
                await asyncio.wait_for(role.cleanup(), 48)
            except Exception as exc:
                lab.note(issue(exc))
                lab.snapshot["unsafe"] = True
            for tag in outstanding:
                if tag not in role.opened:
                    lab.opened.pop(tag, None)
            if role.snapshot.get("unsafe"):
                lab.snapshot["unsafe"] = True
            if role.staff:
                try:
                    await asyncio.wait_for(role.staff.context.close(), 12)
                except Exception as exc:
                    lab.note(issue(exc))
                    lab.snapshot["unsafe"] = True


async def navigation(lab):
    """Only read the logged-in operator's own menus. Do not submit settings."""
    page = await lab.staff.context.new_page()
    page.set_default_timeout(4500)
    try:
        await page.goto(PORTAL + "staff/inbox/", wait_until="domcontentloaded")
        await button(page, "退出登录").first.wait_for()
        links = await page.locator("a[href*='/staff/']:visible").evaluate_all(
            "es=>es.map(e=>[e.innerText.trim(),e.href])"
        )
        expected = ("在线访客", "会话", "已结束会话", "运营设置", "数据统计", "账号管理")
        targets = {
            k: next(
                (
                    href
                    for name, href in links
                    if name.split("\n")[0].strip() == k and href.startswith(PORTAL + "staff/")
                ),
                None,
            )
            for k in expected
        }
        if not all(targets.values()):
            lab.note("未匹配菜单 " + ",".join(k for k, url in targets.items() if not url))
            lab.missing("RBA-01", "当前工作台未确认管理员六项菜单", "BLOCKED_RESOURCE")
            return
        results = []
        history = []
        for key, url in targets.items():
            await page.keyboard.press("/")
            search = page.get_by_placeholder("输入页面名称…")
            await search.fill(key)
            await page.locator(DIALOG).first.get_by_text(key, exact=True).first.click()
            await asyncio.sleep(0.5)
            await page.reload(wait_until="domcontentloaded")
            await page.locator("main").first.wait_for()
            results.append(
                page.url.rstrip("/") == url.rstrip("/") and key in await page.locator("main").first.inner_text()
            )
            await page.go_back(wait_until="domcontentloaded")
            await page.go_forward(wait_until="domcontentloaded")
            history.append(page.url.rstrip("/") == url.rstrip("/"))
        lab.record(
            "RBA-01", 六项可见=len(set(targets.values())) == 6, 菜单与页面一致=all(results), 搜索与历史导航=all(history)
        )
    finally:
        await page.close()


async def transfer_button(lab, owner, x, recipient):
    await owner.guard(x)
    await button(owner.staff, "转接").first.click()
    dlg = owner.staff.locator(DIALOG).first
    label = dlg.locator("label").filter(has_text=recipient)
    await label.wait_for()
    lab.note("转接目标已匹配")
    await label.click()
    if not await label.locator("input").is_checked():
        raise RuntimeError("recipient mismatch")
    # The dialog can change its accessible name to include the selected operator.
    confirm = dlg.get_by_role("button", name=re.compile(r"^(?:确[认定].*转接|转接给|转给|转接$|确认$|确定$)"))
    if not await confirm.count():
        confirm = dlg.locator("button[type=submit]:visible")
    if await confirm.count() != 1 or not await confirm.is_enabled():
        lab.note("确认操作不可唯一识别")
        labels = await dlg.locator("button:visible").all_inner_texts()
        lab.note("可见操作 " + str([re.sub("[^确认定转接取消给交移发送]", "", v) for v in labels]))
        raise RuntimeError("ambiguous transfer")
    await confirm.wait_for()
    lab.note("转接确认按钮就绪")
    await owner.guard(x)
    # The confirmation belongs to the selected operator. Do not retry a transfer.
    await confirm.focus()
    if not await label.locator("input").is_checked():
        raise RuntimeError("recipient changed")
    return confirm


async def delayed_translation(lab, a, b, recipient):
    from app.services.eval.care_retest import accept
    from app.services.eval.care_translate import PAIRS
    from app.services.eval.care_translation_flows import translate, preview, confirm
    from app.services.eval.care_matrix import assess

    tag = lab.tag + "-TR-23"
    original = PAIRS["TR-10"][2]
    extra = "Saya masih di sini."
    visitor = await guest(lab.browser)
    release = asyncio.Event()
    pending = asyncio.Event()
    finished = asyncio.Event()
    pattern = re.compile("/translat")

    observed = []

    async def delay(route):
        pending.set()
        try:
            response = await route.fetch(timeout=36000, max_retries=0)
            await asyncio.wait_for(release.wait(), timeout=30)
            await route.fulfill(response=response)
            observed.append(response.ok)
        except Exception as exc:
            lab.note(issue(exc))
            try:
                await route.abort()
            except Exception as stopped:
                lab.note(issue(stopped))
        finally:
            finished.set()

    try:
        await accept(a, visitor, tag)
        await send(visitor, original)
        await a.staff.route(pattern, delay, times=1)
        await a.panel.locator("article").filter(has_text=original).last.get_by_text("翻译", exact=True).click()
        await asyncio.wait_for(pending.wait(), timeout=15)
        before = await visitor.locator("body").inner_text()
        token = a.opened[tag]
        trigger = await transfer_button(lab, a, tag, recipient)
        await trigger.click()
        await send(visitor, extra)
        b.opened[tag] = a.opened[tag]
        await b.pick(tag)
        if not await button(b.staff, "结束接待").first.is_visible():
            raise ValueError("unverified transfer")
        a.opened.pop(tag)
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=40)
        zh = await translate(b, tag, extra)
        out = await preview(b, tag, "我已接手，请保持窗口开启。", "印度尼西亚语")
        await confirm(b, tag, out)
        rows = await messages(visitor)
        after = await visitor.locator("body").inner_text()
        visible = any(after.count(w) > before.count(w) for w in ("转接", "转交", "更换客服", recipient))
        original_seen = original in await messages(b.panel)
        revoked = not await can_reply(a)
        await b.end(tag)
        from app.services.eval.care_archive import owned_history

        audit = None
        try:
            audit = await owned_history(b, tag, token, recipient, [(out, recipient)])
        except Exception as exc:
            lab.note(issue(exc))
        assess(
            lab,
            "TR-23",
            dict(
                转接前在途=True if observed == [True] else None,
                乙可译=original_seen and bool(zh) and extra in rows and rows[rows.index(extra) :] == [extra, out],
                甲无权=revoked,
                访客交接提示=visible,
                归档作者=all(audit["authors"]) if audit else None,
                唯一实收=rows.count(out) == 1 and (audit["words"].count(out) == 1 if audit else None),
            ),
            dict(
                delayed_response=observed,
                source=extra,
                draft="我已接手，请保持窗口开启。",
                incoming=zh,
                preview=out,
                delivered=rows.count(out),
                archive_authors=audit["authors"] if audit else None,
            ),
            "需复核印尼语语义及归档作者",
            "NEEDS_REVIEW",
        )
    finally:
        release.set()
        if pending.is_set() and not finished.is_set():
            try:
                await asyncio.wait_for(finished.wait(), timeout=39)
            except TimeoutError:
                lab.note("未取得在途翻译回执")
        await a.staff.unroute(pattern, delay)
        for role in b, a:
            await role.finish_guests()
            if role.opened:
                lab.snapshot["unsafe"] = True
        await visitor.context.close()
