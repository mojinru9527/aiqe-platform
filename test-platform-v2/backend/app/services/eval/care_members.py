"""Test5 Camel Live member association. No account or profile data in receipts."""

from __future__ import annotations
import asyncio
import json
import os
import re
from pathlib import Path
from app.services.eval.care_matrix import assess
from app.services.eval.care import PORTAL, WEB
from app.services.eval.care_scope import ENTRY, HOME, MEMBER
from app.services.eval.care_journey import HAND, body, field, ledger, messages, send


def fixtures(project):
    path = Path(os.getenv(f"QA_CARE_MEMBERS_{project}", ""))
    if not path.is_absolute() or not path.is_file():
        return None
    data = json.loads(path.read_text("utf-8-sig"))
    if data.get("environment") != "test5" or data.get("origin", "").rstrip("/") != HOME:
        return None
    pair = [data["accounts"][k] for k in ("pc", "h5")]
    if pair[0]["phone"] == pair[1]["phone"]:
        return None
    return pair


def clean_mobile_account(project, existing_accounts=None):
    """Resolve an optional clean-draft mobile test identity without mutating existing accounts."""
    existing_phones = {
        str(acc.get("phone"))
        for acc in (existing_accounts or [])
        if isinstance(acc, dict) and acc.get("phone")
    }
    dedicated = Path(os.getenv(f"QA_CARE_CLEAN_MEMBER_{project}", ""))
    if dedicated.is_absolute() and dedicated.is_file():
        data = json.loads(dedicated.read_text("utf-8-sig"))
        if data.get("environment") == "test5" and data.get("origin", "").rstrip("/") == HOME:
            acc = data.get("account") or (data.get("accounts") or {}).get("clean_h5")
            if isinstance(acc, dict) and acc.get("phone") and str(acc["phone"]) not in existing_phones:
                return acc
    path = Path(os.getenv(f"QA_CARE_MEMBERS_{project}", ""))
    if path.is_absolute() and path.is_file():
        data = json.loads(path.read_text("utf-8-sig"))
        if data.get("environment") == "test5" and data.get("origin", "").rstrip("/") == HOME:
            acc = (data.get("accounts") or {}).get("clean_h5")
            if isinstance(acc, dict) and acc.get("phone") and str(acc["phone"]) not in existing_phones:
                return acc
    return None


async def login(page, account):
    await page.bring_to_front()
    entry = page.locator("button:visible").filter(has_text=re.compile("REGISTER", re.I)).first
    opened = page.get_by_text(re.compile("Already have an account", re.I)).first
    # SPA headers can hydrate before their handlers. Retry only before entering credentials.
    for attempt in range(3):
        if await opened.is_visible():
            break
        if not page.url.startswith(HOME + "/"):
            raise ValueError("login origin")
        if attempt:
            await page.goto(HOME + ("/my" if attempt == 1 else "/q/news"), wait_until="domcontentloaded")
            await asyncio.sleep(2.5)
        try:
            if not await opened.is_visible() and not await page.locator(".register-content:visible").count():
                await entry.click(timeout=6500)
            await opened.wait_for(timeout=4000)
            break
        except Exception:
            if attempt == 2 or not page.url.startswith(HOME + "/"):
                raise
    if not page.url.startswith(HOME + "/"):
        raise ValueError("login origin")
    await opened.click()
    await asyncio.sleep(0.55)
    await page.get_by_text(re.compile("phone number", re.I)).first.click()
    await asyncio.sleep(0.4)
    region = page.locator(".register-mobile")
    await region.get_by_text(re.compile(r"^\+\d+")).first.click()
    code = str(account["country_code"])
    await page.get_by_text(re.compile(r"^\+" + re.escape(code) + " ")).first.click()
    await asyncio.sleep(0.4)
    if not page.url.startswith(HOME + "/") or "+" + code not in await region.inner_text():
        raise ValueError("origin/region")
    await page.locator("input[type=tel]").fill(account["phone"])
    await page.locator("input[type=password]").fill(account["password"])
    await page.locator(".register-content").get_by_text(re.compile("^login$", re.I)).first.click()
    await page.locator(".homeHeader-avatar:visible").first.wait_for(timeout=16000)
    await asyncio.sleep(2.4)


async def logout(page):
    await page.goto(HOME + "/q/news", wait_until="domcontentloaded")
    await page.bring_to_front()
    avatar = page.locator(".homeHeader-avatar:visible").first
    if not await avatar.is_visible():
        await page.wait_for_load_state("load")
    await avatar.hover(timeout=12000)
    await asyncio.sleep(0.55)
    await page.locator(".homeHeader-setting").first.click()
    await asyncio.sleep(0.45)
    await page.get_by_text("Settings", exact=True).first.click()
    await asyncio.sleep(0.8)
    await page.get_by_text("Log out", exact=True).first.click()
    await asyncio.sleep(1.3)
    dialog = page.locator("[role=dialog]:visible,dialog:visible,.MuiDialog-root:visible").filter(
        has_text=re.compile("log ?out|退出登录", re.I)
    )
    confirm = dialog.get_by_role("button", name=re.compile("^(log ?out|退出登录|确定|确认|confirm|ok|yes)$", re.I))
    if await confirm.count() == 1:
        await confirm.click()
    await page.locator("button:visible").filter(has_text=re.compile("^REGISTER$|^注册$", re.I)).first.wait_for()


def frame(page):
    return next((f for f in page.frames if f.url.startswith(PORTAL + "support/")), None)


def classify_entry_failure(diag: dict) -> str:
    """Distinguish service unavailability from DOM recognition failure or incomplete iframe load."""
    if not isinstance(diag, dict):
        return "unknown"
    if diag.get("iframe_has_composer") is True:
        return "ready"
    status = diag.get("config_http_status")
    if type(status) is int and status >= 500:
        return "service_unavailable"
    if diag.get("ready_state") != "complete" or not diag.get("url_matches_entry"):
        return "page_not_ready"
    if diag.get("support_iframe_count", 0) > 0:
        return "iframe_not_ready"
    if diag.get("entry_button_count", 0) == 0:
        return "service_unavailable" if diag.get("config_enabled") is False else "recognition_failed"
    return "service_unavailable"


async def entry_diagnostics(page, *, config_status=None, config_enabled=None) -> dict:
    """Capture sanitized entry config, page readiness, session isolation and iframe state."""
    ready_state = None
    try:
        ready_state = await page.evaluate("() => document.readyState")
    except Exception:
        ready_state = "unreadable"
    btn = page.get_by_role("button", name=re.compile(r"^(?:Online support|在线客服)$", re.I))
    btn_count = await btn.count()
    btn_visible = await btn.first.is_visible() if btn_count else False
    btn_enabled = await btn.first.is_enabled() if btn_count and btn_visible else False
    all_iframes = await page.locator("iframe").count()
    support_frames = [f for f in page.frames if f.url.startswith(PORTAL + "support/")]
    has_composer = False
    session_isolated = True
    if len(support_frames) == 1:
        try:
            has_composer = await field(support_frames[0]).is_visible()
            article_count = await support_frames[0].locator("article").count()
            draft_val = await field(support_frames[0]).input_value() if has_composer else ""
            session_isolated = article_count <= 1 and not draft_val
        except Exception:
            has_composer = False
    diag = {
        "url_matches_entry": page.url.startswith(ENTRY),
        "ready_state": ready_state,
        "entry_button_count": btn_count,
        "entry_button_visible": btn_visible,
        "entry_button_enabled": btn_enabled,
        "iframe_count": all_iframes,
        "support_iframe_count": len(support_frames),
        "iframe_has_composer": has_composer,
        "session_isolated": session_isolated,
        "config_http_status": config_status,
        "config_enabled": config_enabled,
    }
    diag["failure_kind"] = classify_entry_failure(diag)
    return diag


async def retry_widget(page):
    """Only retry the empty support connection on a safe blank page. Never resend a message."""
    if page.url != ENTRY:
        return False
    frames = [f for f in page.frames if f.url.startswith(PORTAL + "support/")]
    if len(frames) > 1 or await page.locator("iframe").count() != len(frames):
        return False
    scope = frames[0] if frames else page
    if await scope.locator("textarea,article,input,[contenteditable=true],dialog,[role=dialog]").count():
        return False
    retry = scope.get_by_role(
        "button", name=re.compile(r"^(?:Reconnect|Retry|Try again|重试|重新连接|重新加载)$", re.I)
    )
    if await retry.count() != 1 or not await retry.is_visible() or not await retry.is_enabled():
        return False
    if page.url != ENTRY or (frames and not scope.url.startswith(PORTAL + "support/")):
        return False
    await retry.click(timeout=2000)
    return True


async def open_chat(page):
    if not page.url.startswith(ENTRY):
        raise ValueError("origin")
    await page.bring_to_front()
    await asyncio.sleep(1.8)
    clicked = False
    button = page.get_by_role("button", name=re.compile(r"^(?:Online support|在线客服)$", re.I)).first
    for attempt in range(65):
        current = frame(page)
        if attempt == 27:
            await page.bring_to_front()
            if await retry_widget(page):
                await asyncio.sleep(1)
                continue
            if page.url == ENTRY and not await page.locator("iframe").count():
                clicked = False
        if current and await field(current).is_visible():
            await asyncio.sleep(0.5)
            if current == frame(page):
                return current
        elif (
            not clicked
            and not await page.locator("iframe:visible").count()
            and await button.is_visible()
            and await button.is_enabled()
        ):
            try:
                await button.click(timeout=1200)
                clicked = True
            except Exception:
                # A login can replace the frame while waiting for the button.
                clicked = False
        await asyncio.sleep(0.3)
    diag = await entry_diagnostics(page)
    if frame(page):
        raise SupportFrameUnavailable(diagnostics=diag)
    raise SupportEntryUnavailable(diagnostics=diag)


class SupportFrameUnavailable(RuntimeError):
    """An embedded support page was present but had no usable composer."""

    def __init__(self, message: str = "", *, diagnostics: dict | None = None):
        super().__init__(message)
        self.diagnostics = diagnostics or {}


class SupportEntryUnavailable(RuntimeError):
    """The host did not present the expected support frame."""

    def __init__(self, message: str = "", *, diagnostics: dict | None = None):
        super().__init__(message)
        self.diagnostics = diagnostics or {}


async def identity(lab):
    box = lab.staff.locator("aside.user-info:visible").first
    lines = [s.strip() for s in (await box.inner_text()).splitlines() if s.strip()]

    def read(k, offset=1):
        i = lines.index(k) + offset if k in lines else len(lines)
        return lines[i] if 0 <= i < len(lines) else ""

    return dict(
        uid=read("用户 ID"),
        nick=read("用户 ID", -1),
        logged="已登录" in read("Camel Live 登录状态"),
        owner="我" in read("接待客服"),
        source=read("来源"),
    )


async def entitlement_text(page):
    if not page.url.startswith(HOME + "/"):
        return ""
    # Read only explicit entitlement metadata on the signed-in avatar.
    # Marketing copy, an enabled registration button and login alone are insufficient.
    return await page.evaluate(r"""()=>{
      const headers=[...document.querySelectorAll('a.homeHeader-avatar')].filter(a=>a.offsetWidth);
      if(headers.length!==1)return "";
      const texts=[headers[0],...headers[0].querySelectorAll('[aria-label],[title],img[alt],[data-vip-status]')]
        .filter(el=>el.offsetWidth&&getComputedStyle(el).visibility==='visible')
        .flatMap(el=>[el.title,el.alt,el.getAttribute('aria-label'),el.dataset.vipStatus]);
      const found=texts.filter(s=>s&&
        /^(?:non[- ]?vip|not a vip|VIP inactive|VIP active|非\s*VIP|普通会员|VIP已过期|VIP已开通)$/i.test(s.trim()));
      return found.map(s=>/^(?:non[- ]?vip|not a vip|VIP inactive)$/i.test(s.trim())?'非VIP':
        /^VIP active$/i.test(s.trim())?'VIP已开通':s).join('\\n');
    }""")


def membership_evidence(card, anonymous, member, register_enabled):
    """CamelLive login, VIP entitlement and agent registration are different facts."""
    from app.services.eval.care_events import count

    nonvip = re.search(
        r"非\s*VIP|VIP(?:状态|会员)?\s*[:：]?\s*(未开通|否|未激活|已过期|未购买)|普通会员",
        card,
        re.I,
    )
    positive = re.search(r"VIP(?:状态|会员)?\s*[:：]?\s*(已开通|是|已激活|有效|已购买)", card, re.I)
    registered = re.search(r"已登记成交|成交状态\s*[:：]?\s*已成交", card)
    negative = re.search(r"未登记成交|成交状态\s*[:：]?\s*(未成交|未登记)|无\s*VIP\s*购买登记", card, re.I)
    bound = bool(member["uid"] and member["owner"] and not anonymous["logged"] and member["logged"])
    return dict(
        登录非VIP=count(int(bound)) if nonvip and not positive else None,
        仍为会员=count(int(bound)),
        未登记=count(int(bool(registered)), 0) if registered or negative or register_enabled else None,
    )


async def resume_member(lab, page, current, sequence):
    """Only MEM-09 requires a second network interruption and explicit reload."""
    if "MEM-09" not in lab.spec["journey"]:
        if current == frame(page) and await field(current).is_visible():
            return current
        return await open_chat(page)
    ctx = page.context
    await ctx.set_offline(True)
    try:
        await asyncio.sleep(1.1)
    finally:
        await ctx.set_offline(False)
    await page.reload(wait_until="domcontentloaded")
    restored = await open_chat(page)
    lab.record("MEM-09", 重开消息完整=ledger(await messages(restored), sequence))
    return restored


async def members(lab):
    from app.services.eval import care_cross, care_routes

    chosen = set(lab.spec["journey"])
    if lab.scope.get("gap_suite") and lab.scope["member_write"] and lab.staff and "MC-19" in chosen:
        pair = fixtures(lab.es.project_id)
        if pair:
            await lab.attempt("MC-19", lambda: care_cross.simultaneous(lab, pair[0]))
            if lab.opened or lab.snapshot.get("unsafe"):
                return
            await lab.release_idle()
    ctx = await lab.browser.new_context(locale="zh-CN", viewport={"width": 1360, "height": 860})
    ctx.set_default_timeout(8000)
    ctx.set_default_navigation_timeout(25000)
    try:
        page = await ctx.new_page()
        response = await page.goto(ENTRY, wait_until="domcontentloaded")
        if not response or response.status >= 400:
            lab.missing("CARE-HOST " + " ".join(MEMBER), "主站直达页 HTTP 异常", "BLOCKED_ENV")
            return
        f = await open_chat(page)
        lab.record(
            "CARE-HOST", 主站可用=response.ok, 独立窗口=frame(page) is not None, 输入可用=await field(f).is_editable()
        )
        if not lab.scope["member_write"] or not lab.staff:
            lab.missing(
                " ".join(MEMBER),
                "未启用会员写入或坐席",
                "BLOCKED_PERMISSION" if not lab.scope["member_write"] else "BLOCKED_RESOURCE",
            )
            return
        if lab.scope.get("explicit") and not (
            set(lab.spec["journey"])
            & (set(MEMBER) | care_routes.MEMBER | {"MC-17", "MC-22", "MC-24", "MC-29", "INB-03", "INB-04", "INB-07"})
        ):
            return
        accounts = fixtures(lab.es.project_id)
        if accounts and "MC-19" in chosen and not lab.scope.get("gap_suite"):
            # Use independent contexts, so a second login cannot invalidate a later logout test.
            await lab.attempt("MC-19", lambda: care_cross.simultaneous(lab, accounts[0]))
            if lab.opened or lab.snapshot.get("unsafe") or chosen <= {"CARE-HOST", "MC-19"}:
                return
            await page.bring_to_front()
            f = await open_chat(page)
        if not accounts:
            lab.missing(" ".join(MEMBER), "需要项目内两个独立 Test5 会员", "BLOCKED_RESOURCE")
            return
        home = await ctx.new_page()
        await home.goto(HOME + "/q/news", wait_until="domcontentloaded")
        tag = lab.tag + "-M"
        sequence = [tag + "-匿名咨询", tag + "-排队补充"]
        await send(f, sequence[0])
        hand = f.get_by_role("button", name=HAND).first
        bot = await hand.is_visible() and bool(re.search("VIP|Assistant", await body(f)))
        lab.opened[tag] = ""
        await hand.click()
        await asyncio.sleep(0.6)
        waiting = bool(re.search("waiting|queue|connecting|等待人工", await body(f), re.I))
        await send(f, sequence[1])
        await asyncio.sleep(0.5)
        await lab.pick(tag)
        anonymous = await identity(lab)
        await lab.take(tag)
        await asyncio.sleep(0.45)
        lab.record(
            "MEM-01",
            工作台可追溯=ledger(await messages(lab.panel), sequence),
            访客可追溯=ledger(await messages(f), sequence),
        )
        lab.record(
            "HOST-05",
            默认机器人=bot,
            显式排队=waiting,
            来源和匿名=bool(anonymous["source"]) and not anonymous["logged"],
            留言可追查=ledger(await messages(lab.panel), sequence),
        )
        sequence.append(tag + "-坐席回复")
        await lab.say(tag, sequence[-1])
        draft = tag + "-未发"
        await field(f).fill(draft)
        before = await identity(lab)
        from app.services.eval.care_entitlement import with_profile

        entitlement = await with_profile(home, accounts[0], login) if "INB-05" in chosen else None
        if "INB-05" not in chosen:
            await login(home, accounts[0])
        f = await open_chat(page)
        who = await identity(lab)
        await lab.guard(tag)
        merged = ledger(await messages(f), sequence) and ledger(await messages(lab.panel), sequence)
        lab.record(
            "MEM-02",
            匿名及排队消息顺序次数=merged,
            登录接待不中断=who["owner"]
            and who["logged"]
            and not await lab.staff.get_by_role("button", name="接手会话").first.is_visible(),
        )
        lab.record(
            "MEM-10",
            保留策略未确认=None,
            未误发=draft not in await body(lab.staff),
            details={"draft_retained": await field(f).input_value() == draft},
            reason="未发草稿是否保留待产品确认",
        )
        if ("MEM-10", WEB) in lab.rows:
            lab.rows["MEM-10", WEB]["gap"] = "NEEDS_REVIEW"
        await lab.attempt("MEM-03 MC-05 MC-06 INB-03 INB-04", lambda: profile(lab, home, who))
        if "MC-22" in lab.spec["journey"]:
            same = tag + "-repeat"
            await send(f, same)
            await send(f, same)
            lab.record(
                "MC-22",
                主动同文两次=(await messages(f)).count(same) == 2,
                双方各两条=(await messages(lab.panel)).count(same) == 2,
            )
        lab.record("MC-01", 匿名咨询=bot and sequence[0] in await messages(f) and not anonymous["logged"])
        lab.record("MC-02", 排队后接入=waiting and merged and who["owner"])
        lab.record("MC-03", 原坐席=who["owner"] and before["owner"] and who["logged"], 合并有序=merged)
        sequence.extend([tag + "-会员消息", tag + "-会员回复"])
        await send(f, sequence[-2])
        await lab.say(tag, sequence[-1])
        lab.record(
            "MEM-04",
            原坐席持续接待=before["owner"] and who["owner"],
            双向交流=ledger(await messages(f), sequence) and ledger(await messages(lab.panel), sequence),
        )
        lab.record(
            "MC-04",
            续聊一次=who["owner"]
            and ledger(await messages(f), sequence)
            and ledger(await messages(lab.panel), sequence),
        )
        if "MC-15" in chosen and lab.scope["controlled"]:
            await lab.attempt("MC-15", lambda: care_cross.offline(lab, tag, f))
        if "INB-05" in chosen:
            from app.services.eval.care_events import observe

            await lab.guard(tag)
            panel = lab.staff.locator("aside.user-info:visible")
            if await panel.count() != 1:
                lab.missing("INB-05", "会员资料卡不唯一")
            else:
                card = await panel.inner_text()
                action = lab.staff.get_by_role("button", name="登记成交", exact=True)
                enabled = await action.count() == 1 and await action.is_visible() and await action.is_enabled()
                labels = await entitlement_text(home)
                await lab.guard(tag)
                vip_label = "VIP已开通" if entitlement is True else "非VIP" if entitlement is False else ""
                facts = membership_evidence(card + "\n" + labels + "\n" + vip_label, anonymous, who, enabled)
                observe(
                    lab,
                    "INB-05",
                    facts,
                    details={
                        "guest_before": not anonymous["logged"],
                        "member_after": who["logged"],
                        "unregistered_action": enabled,
                        "vip_observed": facts["登录非VIP"] is not None,
                        "header_entitlement": bool(labels),
                        "profile_vip": entitlement,
                    },
                    reason="已对照访客与会员，独立检查 VIP 依据及成交登记状态",
                )
        f = await resume_member(lab, page, f, sequence)
        if "MC-29" in lab.spec["journey"]:
            await lab.attempt("MC-29", lambda: draft_switch(lab, tag))
            await lab.pick(tag)
        stale = None
        if "HOST-03" in chosen:

            async def open_previous():
                nonlocal stale
                previous = await ctx.new_page()
                await previous.goto(ENTRY, wait_until="domcontentloaded")
                pane = await open_chat(previous)
                if tag not in await body(pane) or await field(pane).input_value():
                    return
                await field(pane).fill(tag + "-draft")
                await page.bring_to_front()
                stale = previous

            await lab.attempt("HOST-03", open_previous)
        await logout(home)
        for _ in range(12):
            if not frame(page):
                break
            await asyncio.sleep(0.25)
        closed = not frame(page)
        f = await open_chat(page)
        private = tag not in await body(f) and tag not in await field(f).input_value()
        lab.record("MEM-06", 退出关闭=closed, 匿名无旧正文草稿=private)
        lab.record("MC-07", 退出隔离=private and closed)
        if not private or not closed:
            return
        if "MC-25" in chosen:
            await lab.attempt("MC-25", lambda: care_cross.go_back(lab, tag, page))
            f = await open_chat(page)
        if "MC-10" in chosen:
            await lab.attempt("MC-10", lambda: care_cross.merge(lab, tag, sequence, accounts[0]))
            f = await open_chat(page)
        other = lab.tag + "-N"
        await send(f, other)
        await login(home, accounts[1])
        f = await open_chat(page)
        safe = other in await body(f) and tag not in await body(f) and tag not in await field(f).input_value()
        lab.record("MEM-07", 换号后无原账号内容=safe)
        if chosen & {"MC-08", "INB-07", "HOST-03"}:
            await lab.attempt(
                "MC-08 INB-07 HOST-03", lambda: care_cross.switched(lab, tag, page, f, other, accounts[0], stale)
            )
        if "MC-18" in chosen and lab.scope["controlled"]:
            await lab.attempt("MC-18", lambda: care_cross.ticket(lab, tag, page))
        await logout(home)
        f = await open_chat(page)
        cleared = tag not in await body(f) and other not in await body(f)
        lab.record("LINK-05", 迁移有序=merged, 换号隔离=safe, 退出无泄露=cleared and private)
        lab.record("HOST-04", 合并不重复=merged, 隔离=safe and cleared, 延续接待=who["owner"])
        if not safe or not cleared:
            return
        fresh = lab.tag + "-回访"
        await send(f, fresh)
        await login(home, accounts[0])
        await page.reload(wait_until="domcontentloaded")
        f = await open_chat(page)
        lab.record(
            "MEM-05",
            旧会员和新访客合并=ledger(await messages(f), [*sequence, fresh]),
            无其他账号=other not in await body(f),
        )
        lab.record(
            "MC-17",
            退出为空=cleared,
            重登本人=ledger(await messages(f), [*sequence, fresh]),
            他人隔离=other not in await body(f),
        )
        lab.member_marker = fresh
        await lab.end(tag)
        if "CHAT-04" in chosen:
            await lab.attempt("CHAT-04", lambda: care_cross.archive_member(lab, tag, sequence))
        if "MC-24" in lab.spec["journey"]:
            await logout(home)
            f = await open_chat(page)
            last = tag + "-after"
            await send(f, last)
            await login(home, accounts[0])
            f = await open_chat(page)
            order = [*sequence, fresh, last]
            merged_again = ledger(await messages(f), order)
            await page.reload(wait_until="domcontentloaded")
            f = await open_chat(page)
            lab.record("MC-24", 已结历史合并=merged_again, 重开唯一=ledger(await messages(f), order))
            lab.member_marker = last
        await logout(home)
    finally:
        try:
            # A delayed reply or a failed switch can leave either member selected.
            # Rebind both owned rounds before giving up the staff context.
            if any(lab.tag + suffix in lab.opened for suffix in ("-M", "-N")):
                await lab.finish_guests()
        finally:
            await ctx.close()


async def profile(lab, home, who):
    async def picture(loc):
        return await loc.first.evaluate(
            "e=>[e.currentSrc||e.src, e.complete&&e.naturalWidth>0&&e.getBoundingClientRect().width>0]"
        )

    staff = await picture(lab.staff.locator("aside.user-info:visible img"))
    member = await picture(home.locator("img.homeHeader-avatarImage"))
    await home.locator("a.homeHeader-avatar").first.click()
    await asyncio.sleep(1.4)
    text = await body(home)
    nick = who["nick"]
    assess(
        lab,
        "INB-04",
        dict(有效头像=bool(member[0]) and member[1] and staff[1] and staff[0] == member[0]),
        reason="未确认加载失败及匿名占位回退",
    )
    lab.record("MC-06", 头像加载=staff[1] and member[1], 头像一致=bool(staff[0]) and staff[0] == member[0])
    values = await home.locator("input[type=text]:visible").evaluate_all("es=>es.map(e=>e.value)")
    lab.record(
        "MC-05",
        登录身份=who["logged"] and bool(who["uid"]) and who["uid"] in text,
        昵称一致=bool(nick) and (nick in text or nick in values),
    )
    assess(
        lab,
        "INB-03",
        dict(
            当前身份=who["logged"]
            and bool(who["uid"])
            and who["uid"] in text
            and bool(nick)
            and (nick in text or nick in values),
            头像对应=bool(staff[0]) and staff[0] == member[0] and staff[1] and member[1],
            归属一致=who["owner"],
        ),
        reason="切换迟到与匿名清空需独立观测",
    )
    lab.record(
        "MEM-03",
        已登录=who["logged"],
        用户编号=bool(who["uid"]) and who["uid"] in text,
        昵称=bool(nick) and (nick in text or nick in values),
        头像加载=staff[1] and member[1],
        头像一致=bool(staff[0]) and staff[0] == member[0],
    )


async def draft_switch(lab, tag):
    from app.services.eval.care_journey import guest
    from app.services.eval.care_chat import queue

    chat = await guest(lab.browser)
    second = lab.tag + "-draft"
    try:
        await send(chat, second)
        await queue(lab, chat, second)
        await lab.guard(tag)
        draft = tag + "-staff-draft"
        await field(lab.panel).fill(draft)
        await lab.pick(second)
        await lab.take(second)
        isolated = not await field(lab.panel).input_value() and draft not in await body(chat)
        await lab.pick(tag)
        restored = await field(lab.panel).input_value() == draft
        notice = bool(re.search("放弃草稿|确认丢弃", await body(lab.staff)))
        lab.record("MC-29", 不串草稿=isolated, 保留或明确放弃=restored or notice)
        await field(lab.panel).fill("")
    finally:
        if second in lab.opened:
            await lab.pick(second)
            await lab.end(second)
        await chat.context.close()
