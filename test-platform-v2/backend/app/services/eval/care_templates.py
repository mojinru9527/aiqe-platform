"""Edits limited to explicitly leased temporary seats. Verify both writes and compensation."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from app.services.eval.care import PORTAL
from app.services.eval.care_competition import sessions, return_to_inbox, transfer
from app.services.eval.care_journey import button, field, messages, guest, body, settled
from app.services.eval.care_events import observe, count, same
from app.services.eval.care_matrix import assess
from app.services.eval.care_retest import DIALOG

TEMPLATE_KEYS = "TPL-01 TPL-02 TPL-03 NEXT-07 INB-09 RBA-05 TR-31"


def permitted(project, actors):
    return (
        os.getenv(f"QA_CARE_TEMPORARY_{project}") == "1"
        and len(actors) == len(set(actors)) == 2
        and all(
            re.fullmatch(r"qa6[a-f0-9]{8}", name) and name == os.getenv(f"QA_CARE_{k}_USER_{project}")
            for k, name in zip(("A", "B"), actors, strict=True)
        )
    )


async def read(page, keep=False):
    await button(page, "我的快捷回复").first.click()
    dlg = page.locator(DIALOG).first
    await button(dlg, "取消").first.wait_for()
    await asyncio.sleep(0.45)
    items = await dlg.locator("textarea").evaluate_all("es=>es.map(e=>e.value)")
    if not keep:
        await button(dlg, "取消").first.click()
    return items


async def change(a, base, old, new, cancel=False):
    page = a.staff
    if not page.url.startswith(PORTAL + "staff/") or await read(page, True) != base + old:
        raise ValueError("template list drift")
    dlg = page.locator(DIALOG).first
    area = dlg.locator("textarea")
    for pos in range(len(old), len(new), -1):
        await button(dlg, "删除快捷回复 " + str(len(base) + pos)).first.click()
    for i, value in enumerate(new):
        if i >= len(old):
            await button(dlg, "添加回复").first.click()
        await area.nth(len(base) + i).fill(value)
    add = button(dlg, "添加回复").first
    limited = await area.count() == 15 and (not await add.is_visible() or await add.is_disabled())
    await button(dlg, "取消" if cancel else "保存").first.click()
    await dlg.wait_for(state="hidden")
    await asyncio.sleep(0.7)
    await return_to_inbox(a)
    if await read(page) != base + (old if cancel else new):
        raise ValueError("template write not confirmed")
    return limited


@asynccontextmanager
async def personal(lab, a, initial):
    base = await read(a.staff)
    if len(base) >= 15 or initial in base:
        raise ValueError("no free template slot")
    known = {initial}
    try:
        await change(a, base, [], [initial])

        async def update(old, new, cancel=False):
            known.update(new)
            return await change(a, base, old, new, cancel)

        yield update
    finally:
        try:
            await return_to_inbox(a)
            current = await read(a.staff)
            tail = current[len(base) :]
            if current != base:
                if current[: len(base)] != base or not tail or not set(tail) <= known:
                    raise ValueError("unexpected template drift")
                await change(a, base, tail, [])
            lab.note("临时模板恢复已读回")
        except BaseException:
            lab.snapshot["unsafe"] = True
            raise


async def language(lab, a, b):
    from app.services.eval.care_translation_flows import edge

    p = await guest(lab.browser)
    try:
        async with personal(lab, a, "请告诉我手机型号。"):
            tag = lab.tag + "-TR-31"
            result = await edge(a, "TR-31", tag, p)
            if result:
                facts, details = result
                assess(lab, "TR-31", facts, details, "待双语复核", "NEEDS_REVIEW")
            else:
                lab.missing("TR-31", "已读回个人模板，面板未显示对应选项")
            if tag in a.opened:
                await a.end(tag)
    finally:
        await p.context.close()


async def options_for(role, tag, word):
    """Open the local picker only. A chat re-render can close it before the template list arrives."""
    for attempt in range(2):
        await role.guard(tag)
        if attempt:
            await role.staff.keyboard.press("Escape")
            await asyncio.sleep(0.6)
        await button(role.panel, "快捷回复").first.click()
        option = button(role.staff, word).first
        try:
            await option.wait_for(timeout=3200)
        except Exception:
            # The picker can present an ordinal in its accessible name.
            option = role.staff.get_by_text(word, exact=True).last
            if not await option.is_visible():
                continue
        await role.guard(tag)
        return option
    return None


async def insert(a, tag, word):
    option = await options_for(a, tag, word)
    if not option:
        raise ValueError("missing private template")
    await option.click()
    return await field(a.panel).input_value()


async def sign_in(page, lab, k):
    suffix = str(lab.es.project_id)
    await button(page, "退出登录").first.click()
    password = page.locator("input[type=password]")
    await password.wait_for()
    if not page.url.startswith(PORTAL + "staff/"):
        raise ValueError("origin")
    name = os.environ[f"QA_CARE_{k}_USER_{suffix}"]
    await page.locator("input").first.fill(name)
    await password.fill(os.environ[f"QA_CARE_{k}_PASSWORD_{suffix}"])
    await password.press("Enter")
    await button(page, "退出登录").first.wait_for()
    await asyncio.sleep(0.8)
    if name.lower() not in (await body(page)).lower():
        raise ValueError("identity")


async def limit_templates(lab, a, b):
    word = lab.tag + "-limit-reply"
    async with personal(lab, a, word) as update:
        base = (await read(a.staff))[:-1]
        full = [word + str(i) for i in range(15 - len(base))]
        limited = await update([word], full, True)
        await update([word], full)
        await sign_in(a.staff, lab, "A")
        restored = await read(a.staff) == base + full
        async with sessions(lab, a, b) as create:
            _, x, _ = await create(a, "limit")
            await asyncio.sleep(1.2)
            if not await options_for(a, x, full[-1]):
                raise ValueError("missing limit option")
            await asyncio.sleep(0.45)
            options = [await a.staff.get_by_text(v, exact=True).count() for v in full]
            await a.staff.keyboard.press("Escape")
            await a.end(x)
        await update(full, [word])
        observe(
            lab,
            "TPL-03",
            dict(
                上限十五=count(int(limited)),
                取消还原=count(1),
                重登一致=same([int(restored), *options], [1] * (len(full) + 1)),
            ),
            details={"template_menu_ready": True},
        )


async def templates(lab, a, b):
    if not permitted(lab.es.project_id, [a.operator, b.operator]):
        lab.missing(TEMPLATE_KEYS.replace("TR-31", ""), "缺少专用临时账号租约", "BLOCKED_RESOURCE")
        return
    chosen = set(lab.spec["journey"])
    if "TR-31" in chosen:
        await lab.attempt("TR-31", lambda: language(lab, a, b))
        if a.opened or lab.snapshot.get("unsafe"):
            return
    if "TPL-03" in chosen:
        await lab.attempt("TPL-03", lambda: limit_templates(lab, a, b))
        if a.opened or b.opened or lab.snapshot.get("unsafe"):
            return
    if not (chosen & set(TEMPLATE_KEYS.split()) - {"TR-31", "TPL-03"}):
        return
    word = lab.tag + "-reply"
    edited = word + "-new"
    async with personal(lab, a, word) as update:
        isolated = word not in await read(b.staff)
        if "RBA-05" in chosen:
            # Switch inside one disposable browser profile.
            async with sessions(lab, a, b) as create:
                _, x, _ = await create(a, "cache")
                await a.end(x)
                try:
                    await sign_in(a.staff, lab, "B")
                    observe(
                        lab,
                        "RBA-05",
                        dict(
                            上个角色页面清除=count(1, 0) if a.operator in await body(a.staff) else None,
                            模板正文隔离=count(int(word in await read(a.staff) or x in await body(a.staff)), 0),
                        ),
                        reason="同权坐席切换仅验证个人缓存，跨权限角色另需独立授权",
                        category="BLOCKED_RESOURCE",
                    )
                finally:
                    await sign_in(a.staff, lab, "A")
        if "INB-09" in chosen:
            async with sessions(lab, a, b) as create:
                p, x, _ = await create(a, "draft")
                draft = await insert(a, x, word)
                await transfer(a, b, x)
                q, _y, _ = await create(a, "second")
                observe(
                    lab,
                    "INB-09",
                    dict(
                        草稿未发=count((await messages(p)).count(word), 0) if draft == word else None,
                        访客隔离=count(int(word in await field(a.panel).input_value() or word in await messages(q)), 0),
                        私人模板隔离=count(int(not isolated or word in await field(b.panel).input_value()), 0),
                    ),
                )
        if chosen & {"TPL-01", "TPL-02"}:
            async with sessions(lab, a, b) as create:
                p, x, _ = await create(a, "personal")
                if word == x or word in await messages(p):
                    raise ValueError("template collides with existing message")
                draft = await insert(a, x, word)
                await asyncio.sleep(0.7)
                sent = (await messages(p)).count(word)
                await a.guard(x)
                await field(a.panel).press("Enter")
                await asyncio.sleep(1)
                delivered = (await settled(lambda: messages(p), word)).count(word)
                await a.end(x)
                if "TPL-02" in chosen:
                    async with personal(lab, b, word) as other:
                        await other([word], [edited])
                        observe(
                            lab,
                            "TPL-02",
                            dict(
                                仅本人可改=count(
                                    int(
                                        isolated
                                        and word in await read(a.staff)
                                        and edited not in await read(a.staff)
                                        and word not in await read(lab.staff)
                                    )
                                ),
                                仅明确发送=same([sent, delivered, int(draft == word)], [0, 1, 1]),
                            ),
                            details={"template_distinct": True},
                        )
                if "TPL-01" in chosen:
                    await update([word], [edited], True)
                    await update([word], [edited])
                    await update([edited], [])
                    history = (await messages(p)).count(word)
                    observe(
                        lab,
                        "TPL-01",
                        dict(
                            增改删唯一=count(int(word not in await read(a.staff))),
                            取消未提交=count(1),
                            历史不变=same([delivered, history], [1, 1]),
                        ),
                        details={"template_distinct": True},
                    )
    observe(
        lab,
        "NEXT-07",
        dict(保存持久=count(1), 他人隔离=count(int(isolated)), 删除持久=count(int(word not in await read(a.staff)))),
    )


async def statistics(lab, a, b):
    page = await a.staff.context.new_page()
    page.set_default_timeout(6000)
    url = PORTAL + "staff/statistics/"
    pattern = re.compile(re.escape(PORTAL) + r".*/conversions(?:\?|$)")
    skipped = []

    async def fail(route):
        if route.request.method == "GET":
            skipped.append(True)
            await route.abort()
        else:
            await route.continue_()

    try:
        await page.goto(url, wait_until="domcontentloaded")
        table = page.locator("table").first
        await table.wait_for()
        text = await table.inner_text()
        allowed = b.operator not in text and lab.operator not in text
        facts = dict(权限范围=count(int(allowed)) if a.operator in text else None)
        if lab.scope.get("controlled"):
            await page.route(pattern, fail)
            await page.reload(wait_until="domcontentloaded")
            await asyncio.sleep(2)
            if skipped:
                facts["失败非零值"] = count(int(bool(re.search("失败|出错|重试|错误", await body(page)))))
            await page.unroute(pattern, fail)
            await page.reload(wait_until="domcontentloaded")
            await table.wait_for()
        observe(lab, "KPI-08", facts, reason="慢响应前后需可区分的两组统计数据")
    finally:
        await page.close()
