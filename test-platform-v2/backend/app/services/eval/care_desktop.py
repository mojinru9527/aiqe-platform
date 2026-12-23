"""Desktop acceptance, using disposable browser contexts and only our own smoke conversation."""

from __future__ import annotations

import asyncio
import time
import traceback

from app.services.eval.care import PORTAL, WEB, result
from app.services.eval.evidence import check
from app.services.eval.mobile_h5 import store_screenshots


async def logout_probe(browser, marker, user, password):
    tag, prefix = marker
    if not tag or not prefix:
        raise ValueError("本次会话标记不可用")
    context = await browser.new_context(locale="zh-CN")
    page = await context.new_page()
    page.set_default_timeout(7000)
    button = page.get_by_role("button", name="退出登录")
    pwd = page.locator("input[type=password]")
    try:
        await page.goto(PORTAL + "staff/", wait_until="domcontentloaded")
        await pwd.wait_for()
        if not page.url.startswith(PORTAL + "staff/"):
            raise ValueError("坐席登录地址不匹配")
        await page.locator("input").first.fill(user)
        await pwd.fill(password)
        await pwd.press("Enter")
        await button.wait_for()
        history = await context.new_page()
        history.set_default_timeout(7000)
        await history.goto(PORTAL + "staff/history/", wait_until="domcontentloaded")
        # Never open a different visitor's record.
        row = history.locator("tr").filter(has_text=prefix)
        await row.get_by_text("查看记录").click()
        message = history.get_by_text(tag + " W 排队留言", exact=False).first
        await message.wait_for()
        await page.bring_to_front()
        await page.goto(PORTAL + "staff/history/", wait_until="domcontentloaded")
        await button.wait_for()
        await button.click()
        await pwd.wait_for()
        await history.bring_to_front()
        start = time.monotonic()
        visible = await message.is_visible()
        cleared = None
        for _ in range(30):
            if not await message.is_visible():
                cleared = round((time.monotonic() - start) * 1000)
                break
            await asyncio.sleep(0.2)
        # Refresh the second tab. Use the signing-out tab for browser back.
        await history.reload(wait_until="domcontentloaded")
        await history.locator("input[type=password]").wait_for()
        refreshed = not await message.is_visible()
        await page.bring_to_front()
        await page.go_back(wait_until="domcontentloaded")
        returned = None
        for _ in range(25):
            if await page.locator("article:visible").count() or await page.get_by_text(tag, exact=False).count():
                returned = False
                break
            if await page.locator("input[type=password]").is_visible():
                returned = True
                break
            await asyncio.sleep(0.2)
        return [
            check("退出后另一标签首帧仍可读本次留言", visible, False),
            check("旧正文已隐藏", cleared is not None, True),
            # A clean screen alone does not prove that actions are denied.
            check("服务端拒绝旧身份读写仍需独立证据", None, True),
        ], {
            "refreshed": refreshed,
            "returned": returned,
            "first_clear_ms": cleared,
            "classification": "页面可见性，不推断服务端授权",
        }
    finally:
        try:
            if await button.is_visible():
                await button.click()
                await pwd.wait_for()
        finally:
            await context.close()


async def desktop(es, receipts, marker, user, password, keys):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            for key in keys:
                try:
                    if key == "AUTH-09":
                        if marker:
                            checks, details = await logout_probe(browser, marker, user, password)
                            receipts[key] = result(WEB, checks, details)
                            receipts["AUTH-08"] = result(
                                WEB,
                                [
                                    check("刷新要求重新登录", details["refreshed"], True),
                                    check("返回未见旧正文", details["returned"], True),
                                ],
                                {"model": "Desktop Chromium", "source": "logout_probe"},
                            )
                        continue
                    context = await browser.new_context(locale="zh-CN", viewport={"width": 1366, "height": 880})
                    try:
                        page = await context.new_page()
                        page.set_default_timeout(7000)
                        await page.goto(PORTAL + ("staff/" if key == "AUTH-03" else ""), wait_until="domcontentloaded")
                        await page.locator("input[type=password]" if key == "AUTH-03" else "textarea").first.wait_for()
                        if not page.url.startswith(PORTAL):
                            raise ValueError("目标站点变化")
                        await page.wait_for_timeout(650)
                        if key == "OPEN-07":
                            await page.set_viewport_size({"width": 390, "height": 844})
                        details = {}
                        checks = await exercise(page, key, details)
                        if key == "OPEN-07":
                            for attempt in range(2, 5):
                                # Repeat in a new visitor context. Keep any intermittent failure.
                                await context.close()
                                context = await browser.new_context(
                                    locale="zh-CN", viewport={"width": 390 if attempt == 2 else 1280, "height": 844}
                                )
                                page = await context.new_page()
                                page.set_default_timeout(7000)
                                await page.goto(PORTAL, wait_until="domcontentloaded")
                                await page.locator("textarea").first.wait_for()
                                for observation in await exercise(page, key):
                                    observation["check"] += f" · 第{attempt}轮"
                                    checks.append(observation)
                        shots = store_screenshots(es.project_id, es.id, {"screenshot_png": await page.screenshot()})
                        checks.append(check("截图", True if shots else None, True))
                        receipts[key] = result(
                            WEB, checks, {"screenshots": shots, "model": "Desktop Chromium", **details}
                        )
                    finally:
                        await context.close()
                except Exception as exc:
                    line = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
                    receipts[key] = result(
                        WEB,
                        [check("专项观测", None, True)],
                        reason=f"需复核页面及会话状态 ({type(exc).__name__} {line})",
                    )
        finally:
            await browser.close()


async def exercise(page, key, details=None):
    if key == "AUTH-03":
        field = page.locator("input").nth(1)
        await field.fill("sample-123")
        states = [await field.get_attribute("type")]
        for _ in range(2):
            await page.locator("button[type=button]").first.click()
            states.append(await field.get_attribute("type"))
        await field.fill("")
        return [check("示例密码显隐切换", states, ["password", "text", "password"])]
    field = page.locator("textarea:visible").last
    if key == "MSG-01":
        flags = []
        for value in ("", " \n ", "1", "球" * 1999, "球" * 2000):
            await field.fill(value)
            flags.append(await page.get_by_role("button", name="发送消息").is_enabled())
        await field.fill("球" * 1999)
        await field.press("End")
        await page.keyboard.type("ab")
        return [
            check("空白与有效输入发送状态", flags, [False, False, True, True, True]),
            check("输入上限", len(await field.input_value()), 2000),
        ]
    if key == "MSG-02":
        await field.focus()
        await page.keyboard.insert_text("球" * 2001)
        await page.wait_for_timeout(300)
        length = len(await field.input_value())
        hint = await page.evaluate(r"/(2000|2,000|过长|超长|超出|字数)/.test(document.body.innerText)")
        return [
            check("静默截断", length < 2001 and not hint, False),
            check("超限未提交及零入账需要独立验证", None, True),
        ]
    if key == "OPEN-07":
        question = "怎么买 VIP？"
        btn = page.get_by_role("button", name=question, exact=True)
        if not await btn.first.is_visible():
            btn = page.get_by_role("button", name="购买方式", exact=True)

        async def count():
            # Count only sent chat bubbles. The shortcut itself can disappear or
            # reappear as the composer receives focus.
            return await page.locator("article.chat-end .chat-bubble").evaluate_all(
                """(bs,q)=>bs.filter(b=> (b.querySelector("p")||b).innerText.trim()===q).length""", question
            )

        start = await count()
        await btn.dblclick(delay=65)
        await page.wait_for_timeout(1600)
        after = await count()
        checks = [check("双击新增问题次数", after - start if after > start else None, 1)]
        if await btn.is_visible():
            await btn.click()
            await page.wait_for_timeout(1400)
            checks.append(check("新意图新增问题次数", await count() - after, 1))
        else:
            checks.append(check("新意图可核对", None, True))
        checks.append(check("成功后无错误反馈", await page.get_by_text("重试", exact=False).count(), 0))
        return checks
    if key != "VIEW-04":
        raise ValueError("未支持的桌面检查")
    checks = []
    for width in (320, 375, 390):
        await page.set_viewport_size({"width": width, "height": 780})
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
            if width != 320 and lang not in ("Español", "Português (Brasil)", "Português (Portugal)"):
                continue
            await page.locator("button:visible").first.click()
            await page.locator("button:visible").filter(has_text=lang).last.click()
            await page.evaluate("document.fonts.ready")
            await page.wait_for_timeout(650)
            await page.locator("button:visible").first.click()
            selected = page.locator('[aria-checked="true"]:visible').filter(has_text=lang)
            confirmed = await selected.count() == 1
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(250)
            metrics = await page.evaluate("""() => {
                const visible = s=>[...document.querySelectorAll(s)].filter(e=>{
                    const r=e.getBoundingClientRect();return r.width>0&&r.height>0
                });
                const controls = visible("button,textarea");
                const content = visible(".transcript,.chat-bubble,textarea");
                const actions=visible(".chat-controls > button.btn-primary");
                const questions=visible("button.btn-secondary");
                const edge=e=>e?Number(e.getBoundingClientRect().right.toFixed(2)):null;
                return {width:innerWidth,input:visible("textarea").length,
                    dpr:devicePixelRatio,scale:window.visualViewport?.scale,language:document.documentElement.lang,
                    hand:edge(actions[0]),faq:edge(questions.at(-1)),count:questions.length,
                    rightmost:Math.max(...controls.map(e=>edge(e))),
                    body:content.length>1&&content.every(e=>e.scrollWidth<=e.clientWidth+1)
                      &&document.documentElement.scrollWidth<=innerWidth+1,
                    overflow:controls.filter(e=>{
                      const r=e.getBoundingClientRect();
                      return r.left< -0.5||r.right>innerWidth+.5||e.scrollWidth>e.clientWidth+1
                    }).length}
            }""")
            if details is not None:
                details.setdefault("layout_samples", []).append(dict(requested=lang, selected=confirmed, **metrics))
            bound = (
                confirmed
                and metrics["width"] == width
                and metrics["input"] == 1
                and metrics["count"] >= 3
                and metrics["hand"] is not None
            )
            checks.append(check(f"{lang} {width}px 越界控件数", metrics["overflow"] if bound else None, 0))
            checks.append(check(f"{lang} {width}px 正文布局", metrics["body"] if bound else None, True))
    return checks
