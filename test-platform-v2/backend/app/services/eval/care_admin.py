"""Form probes in disposable tabs. Never submit account, setting or proactive chat forms."""

import asyncio
import re

from app.services.eval.care import PORTAL
from app.services.eval.care_journey import button, field
from app.services.eval.care_matrix import assess
from app.services.eval.care_retest import DIALOG


async def boundary(box, limit, start=""):
    """Observe the actual pasted value and visible feedback, not just maxlength."""
    value = start + "a" * (limit - len(start))
    await box.fill(value)
    exact = await box.input_value() == value
    await box.fill(value + "x")
    await box.blur()
    await asyncio.sleep(0.3)
    length = len(await box.input_value())
    warning = await box.evaluate(r"""e=>{
      const container=e.closest('dialog,form,fieldset,[role=dialog]')||e.parentElement.parentElement;
      return /超过|超出|过长|超限|最多|不能多于|截断|已达上限/.test(container.innerText)
       || e.getAttribute('aria-invalid')==='true'||e.validity.tooLong
    }""")
    await box.fill("")
    return exact, warning, {"limit": limit, "attempted": limit + 1, "retained": length, "warning": warning}


async def accounts(lab, page):
    await button(page, "新建账号").first.click()
    dlg = page.locator(DIALOG).first
    box = dlg.locator("input:visible").first
    if "ACC-03" in lab.spec["journey"]:
        exact, warning, proof = await boundary(box, 64)
        rejected = []
        for value in ["ab", "_abc", "中文a", "abc d", "abc", "A9._-"]:
            await box.fill(value)
            await box.blur()
            rejected.append(await box.evaluate("e=>!e.validity.valid||e.getAttribute('aria-invalid')==='true'"))
        assess(
            lab,
            "ACC-03",
            dict(
                非法拒绝=True if all(rejected[:4]) else None, 合法保留=exact and not any(rejected[4:]), 超限明示=warning
            ),
            proof,
        )
    if "ACC-05" in lab.spec["journey"]:
        await box.fill(lab.tag)
        pw = dlg.locator("input[type=password]")
        required = await pw.evaluate("e=>e.required")
        await pw.fill("QA-cancel-only")
        await page.keyboard.press("Escape")
        await button(page, "新建账号").first.click()
        assess(
            lab,
            "ACC-05",
            dict(
                口令必填=True if required else None,
                取消未创建=not await page.locator("tbody tr").filter(has_text=lab.tag).count(),
                再开无授权=not await pw.input_value() and not await box.input_value(),
            ),
        )


async def abandon(lab, page):
    from app.services.eval.care_events import observe, count

    async def open_editor(page=page):
        await button(page, "欢迎语与 VIP 广告权益").first.click()
        await page.get_by_role("button", name=re.compile("^编辑语言")).first.wait_for()

    async def select_language(name, page=page):
        await page.get_by_role("button", name=re.compile("^编辑语言")).first.click()
        await page.get_by_text(name, exact=True).last.click()
        await page.get_by_role("button", name=re.compile("^编辑语言.*" + name)).first.wait_for()
        box = page.locator("main textarea:visible").last
        await box.wait_for()
        await asyncio.sleep(0.45)
        return box

    writes = []

    async def read_only(route):
        if route.request.method in {"GET", "HEAD", "OPTIONS"}:
            await route.continue_()
        else:
            url = route.request.url.split("?")[0]
            if not re.search(r"/(?:heartbeat|ping|telemetry|metrics|presence|auth/activity)/?$", url):
                writes.append(route.request.method)
            await route.abort()

    await open_editor()
    box = await select_language("英语")
    await asyncio.sleep(0.45)
    old = await box.input_value()
    other_before = await (await select_language("阿拉伯语")).input_value()
    box = await select_language("英语")
    if await box.input_value() != old:
        raise ValueError("unstable editor")
    await page.route("**/*", read_only)
    await box.fill(lab.tag)
    other = await select_language("阿拉伯语")
    isolated = await other.input_value() == other_before and lab.tag not in other_before
    # Keep the edited tab write-blocked. A separate reader avoids mistaking a
    # local draft or a blocked reload request for a published configuration.
    reader = await page.context.new_page()
    reader.set_default_timeout(8500)
    try:
        await reader.goto(PORTAL + "staff/answers/", wait_until="domcontentloaded")
        await button(reader, "退出登录").first.wait_for()
        await open_editor(reader)
        published = await (await select_language("英语", reader)).input_value()
        secondary = await (await select_language("阿拉伯语", reader)).input_value()
    finally:
        await reader.close()
    observe(
        lab,
        "SET-14",
        dict(
            发布未变=count(int(published == old and secondary == other_before)) if not writes else None,
            跨语言隔离=count(int(isolated and lab.tag not in secondary)),
        ),
        details={"blocked_methods": writes},
        reason="编辑期间拦截到未识别写请求，需隔离验证" if writes else "",
    )


async def settings(lab, page):
    if "SET-07" not in lab.spec["journey"]:
        return
    await page.locator("label").filter(has_text="自助购买").first.click()
    box = page.locator("input[type=url]:visible")
    exact, warning, proof = await boundary(box, 2048, "https://example.invalid/")
    invalid = []
    for value in ("", "http://example.invalid/", "https://example:sample@example.invalid/"):
        await box.fill(value)
        await box.blur()
        invalid.append(
            await box.evaluate("e=>!e.validity.valid||e.getAttribute('aria-invalid')==='true'")
            or await button(page, "保存设置").first.is_disabled()
        )
    assess(
        lab,
        "SET-07",
        dict(长度边界=exact, 超限明示=warning, 拒绝危险链接=True if all(invalid) else None),
        proof,
        "未提交全局配置，未观察到的服务端校验不作推断",
    )


async def inbox(lab, page):
    if "RBA-06" in lab.spec["journey"]:
        await lab.attempt("RBA-06", lambda: sidebar(lab, page))
        await page.set_viewport_size({"width": 1440, "height": 900})
    box = page.locator("input[type=search]:visible").first
    if "RBA-09" in lab.spec["journey"]:
        await lab.attempt("RBA-09", lambda: shortcuts(lab, page, box))
    if "INB-02" not in lab.spec["journey"]:
        return
    exact, warning, proof = await boundary(box, 100)
    await box.fill(" ")
    await box.fill(lab.tag + "-a")
    await box.fill(lab.tag + "-b")
    await asyncio.sleep(0.75)
    await box.fill("")
    assess(lab, "INB-02", dict(边界保留=exact, 超限明示=warning), proof, "表单观测，双坐席目标需独立核验")


async def sidebar(lab, page):
    await page.set_viewport_size({"width": 320, "height": 700})
    trigger = button(page, "打开导航").first
    await trigger.press("Enter")
    await asyncio.sleep(0.5)
    links = await page.locator("a[href*='/staff/']:visible").all_inner_texts()
    await page.keyboard.press("Escape")
    await asyncio.sleep(0.45)
    lab.record(
        "RBA-06",
        小屏菜单可达=all(
            any(k in title for title in links)
            for k in ("在线访客", "会话", "已结束会话", "运营设置", "数据统计", "账号管理")
        ),
        焦点返回=await trigger.evaluate("e=>document.activeElement===e"),
        未遮挡=await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        and not await page.locator("aside.staff-sidebar:visible").count(),
    )


async def shortcuts(lab, page, box):
    dialog = page.locator(DIALOG).first
    await box.focus()
    await box.press("/")
    await box.dispatch_event("compositionstart")
    await box.dispatch_event("keydown", {"key": "/", "isComposing": True, "bubbles": True})
    await box.dispatch_event("compositionend")
    stayed = not await dialog.is_visible() and await box.input_value() == "/"
    await box.fill("")
    await box.blur()
    await page.keyboard.press("/")
    await asyncio.sleep(0.35)
    opened = await page.get_by_placeholder("输入页面名称…").is_visible()
    await page.keyboard.press("Escape")
    await asyncio.sleep(0.3)
    lab.record(
        "RBA-09",
        组词未导航=stayed,
        普通搜索=opened,
        逐层关闭=opened and not await dialog.is_visible() and await box.is_visible(),
        details={"composition": "synthetic DOM events"},
    )


async def visitors(lab, page):
    contexts = []
    try:
        keys = []
        for _ in range(2):
            context = await lab.browser.new_context(locale="zh-CN")
            contexts.append(context)
            visitor = await context.new_page()
            visitor.set_default_timeout(7500)
            async with visitor.expect_response(lambda r: r.url.split("?")[0].endswith("/api/chat")) as hit:
                await visitor.goto(PORTAL, wait_until="domcontentloaded")
            token = (await (await hit.value).json()).get("conversation_id", "")[:8]
            if not re.fullmatch("[a-zA-Z0-9-]{8}", token):
                raise ValueError("unknown guest")
            keys.append(token)
        if len(set(keys)) != 2:
            raise ValueError("guest isolation")
        await page.reload(wait_until="domcontentloaded")

        async def open_form(key):
            own = page.locator("tbody tr").filter(has_text=key)
            await own.get_by_text("发起聊天", exact=True).click()
            return field(page.locator(DIALOG).first)

        box = await open_form(keys[0])
        await box.fill(" \n ")
        empty = await button(page, "发送并接待").first.is_disabled()
        limit = await box.evaluate("e=>e.maxLength")
        if not 0 < limit <= 10000:
            raise ValueError("unknown boundary")
        exact, warning, proof = await boundary(box, limit, "测\n试")
        await box.fill(lab.tag)
        await page.keyboard.press("Escape")
        other = await open_form(keys[1])
        assess(
            lab,
            "VIS-04",
            dict(空白禁发=empty, 边界保留=exact, 超限明示=warning, 无跨人草稿=lab.tag not in await other.input_value()),
            proof,
        )
    finally:
        for context in contexts:
            await context.close()


async def probe(lab, path, fn):
    page = await lab.staff.context.new_page()
    page.set_default_timeout(6000)
    try:
        await page.goto(PORTAL + "staff/" + path + "/", wait_until="domcontentloaded")
        await button(page, "退出登录").first.wait_for()
        await fn(lab, page)
    finally:
        await page.close()


async def forms(lab):
    from app.services.eval.care_inspect import inspect

    from app.services.eval.care_access import self_management, accessible

    await inspect(lab)
    if "ACC-14" in lab.spec["journey"]:
        try:
            await asyncio.wait_for(probe(lab, "accounts", self_management), 30)
        except Exception as exc:
            lab.missing("ACC-14", "管理员本人操作受限，确认框不可验证 " + type(exc).__name__, "BLOCKED_PERMISSION")
    if "UX-02" in lab.spec["journey"] and lab.scope.get("controlled") and not lab.opened:
        await lab.attempt("UX-02", lambda: accessible(lab))
    for keys, fn in [
        ("ACC-03 ACC-05", accounts),
        ("SET-07", settings),
        ("SET-14", abandon),
        ("INB-02 RBA-06 RBA-09", inbox),
        ("VIS-04", visitors),
    ]:
        if set(keys.split()).intersection(lab.spec["journey"]):
            await lab.attempt(keys, lambda f=fn: probe(lab, "answers" if f is abandon else f.__name__, f))
