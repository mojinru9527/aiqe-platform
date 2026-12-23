"""Notification tests in disposable contexts of project-owned temporary staff."""

import asyncio
import re

from app.services.eval.care import PORTAL
from app.services.eval.care_competition import sessions, tab, tabs, transfer
from app.services.eval.care_events import count, observe, same
from app.services.eval.care_journey import button, field, messages, settled, send
from app.services.eval.care_matrix import assess


async def sound(page, desired=None):
    control = (
        page.locator("button:visible,[role=switch]:visible")
        .filter(has_text=re.compile("提示音|声音提醒"))
        .or_(page.locator("[aria-label*=提示音]:visible,[title*=提示音]:visible,[aria-label*=声音提醒]:visible"))
    )
    if await control.count() != 1:
        raise ValueError("no unique sound preference")

    async def read():
        state = await control.evaluate("""e=>{
            const flag=e.getAttribute('aria-checked')||e.getAttribute('aria-pressed');
            if(flag==='true'||flag==='false')return Number(flag==='true');
            const label=e.title||e.getAttribute('aria-label')||e.innerText;
            return /^关闭(提示音|声音提醒)/.test(label)?1:/^开启(提示音|声音提醒)/.test(label)?0:null
        }""")
        if type(state) is not int:
            raise ValueError("unknown sound preference")
        return state

    if desired is not None and await read() != desired:
        await control.click()
        await asyncio.sleep(0.4)
    return await read()


async def preferences(lab, a, b):
    async with sessions(lab, a, b) as create, tab(a) as other:
        visitor, tag, _ = await create(b, "sound")
        ctx = a.staff.context
        pages = (a.staff, other.staff)
        initial = [await sound(p) for p in pages]

        async def permissions():
            return [await p.evaluate("Notification.permission") for p in pages]

        try:
            await ctx.grant_permissions([], origin=PORTAL.rstrip("/"))
            denied = await permissions()
            await sound(pages[0], 1)
            await sound(pages[1], 0)
            states = [[await sound(p)] for p in pages]
            await transfer(b, a, tag)
            incoming = tag + "-incoming"
            await send(visitor, incoming)
            await a.guard(tag)
            received = await settled(lambda: messages(a.panel), incoming)
            reply = tag + "-reply"
            await a.say(tag, reply)
            rows = await settled(lambda: messages(visitor), reply)
            await ctx.clear_permissions()
            await ctx.grant_permissions(["notifications"], origin=PORTAL.rstrip("/"))
            await asyncio.sleep(0.5)
            granted = await permissions()
            observe(
                lab,
                "RBA-07",
                dict(
                    页签一致=same(states, [[1], [0]]),
                    拒绝可恢复=same(granted, ["granted"] * 2)
                    if denied == ["denied"] * 2 and granted == ["granted"] * 2
                    else None,
                    聊天正常=count(rows.count(reply)) if received.count(incoming) == 1 else None,
                ),
                details={
                    "transferred": True,
                    "prior_denied": denied == ["denied"] * 2,
                    "sound_states": states,
                    "permissions": [denied, granted],
                },
                reason="浏览器权限未按请求切换，不能验证拒绝后的应用恢复"
                if granted != ["granted"] * 2 or denied != ["denied"] * 2
                else "",
                category="BLOCKED_RESOURCE",
            )
            # Close while the verified recipient still has this conversation.
            # Resolving it again via both inboxes is only for interrupted transfers.
            await a.guard(tag)
            await a.end(tag)
        finally:
            await ctx.clear_permissions()
            for page, state in zip(pages, initial, strict=True):
                await sound(page, state)


async def private_surface(page, markers):
    from playwright.async_api import Error

    try:
        return await read_surface(page, markers)
    except Error as exc:
        if "execution context was destroyed" not in str(exc).lower():
            raise
        await page.wait_for_load_state("domcontentloaded", timeout=3000)
        view = await read_surface(page, markers)
        view["navigation_retry"] = True
        return view


async def read_surface(page, markers):
    if not page.url.startswith(PORTAL + "staff/"):
        raise ValueError("unexpected staff page")
    return await page.evaluate(
        """([reply,draft,late])=>{
        const visible=e=>e.getClientRects().length>0&&getComputedStyle(e).visibility!=='hidden';
        const body=document.body.innerText;
        const hit=(selector,marker)=>[...document.querySelectorAll(selector)].some(
            e=>visible(e)&&e.innerText.includes(marker));
        const inputs=[...document.querySelectorAll('textarea,input:not([type=password])')].filter(visible);
        const notices=[...document.querySelectorAll(
             '[role=alert],[role=status],[class*=notification]')].filter(visible);
        return {background:document.hidden,loaded:document.readyState==='complete'&&
            !!document.querySelector('input[type=password],section.agent-chat, a.queue-item,aside.user-info'),
            reply:body.includes(reply),draft:inputs.some(e=>e.value.includes(draft)),
            late:body.includes(late),alert:notices.some(e=>e.innerText.includes(late)),
            login:!!document.querySelector('input[type=password]'),
            authenticated:[...document.querySelectorAll("button")].some(
                b=>visible(b)&&b.innerText.trim()==="退出登录"),
            late_panel:hit('section.agent-chat article',late),
            late_queue:hit('a.queue-item,button.queue-item',late),
            reply_panel:hit('section.agent-chat article',reply),
            reply_queue:hit('a.queue-item,button.queue-item',reply),
            panel:[...document.querySelectorAll('section.agent-chat')].some(e=>visible(e)&&e.innerText.includes(reply))}
    }""",
        markers,
    )


def logout_trace(samples):
    """Preserve immediate and delayed evidence separately, even when the old tab clears itself."""
    return {
        "transcript_samples": [i for i, sample in enumerate(samples) if sample.get("reply_panel") is True],
        "queue_samples": [i for i, sample in enumerate(samples) if sample.get("reply_queue") is True],
        "draft_samples": [i for i, sample in enumerate(samples) if sample.get("draft") is True],
        "complete": len(samples) == 4
        and all(
            s.get("loaded") is True and all(type(s.get(k)) is bool for k in ("reply_panel", "reply_queue", "draft"))
            for s in samples
        ),
    }


def privacy_facts(before, signed_out, switched, control, sent):
    # A shared team inbox can legitimately show B a previously closed conversation.
    # An old tab that still shows the reply after logout is independently actionable.
    if not before["panel"] or not before["draft"] or not signed_out or not switched:
        raise ValueError("privacy baseline missing")
    after_logout = any(s["reply"] or s.get("reply_panel") is True for s in signed_out)
    post = any(s["reply"] for s in switched)
    exposed_draft = any(s["draft"] for s in [*signed_out, *switched])
    late_exposed = any(s["alert"] for s in switched)
    return dict(
        旧通知无泄露=False if sent and late_exposed and not control["alert"] else None,
        旧页签隔离=False if after_logout else None if post and control["reply"] else not post,
        草稿隔离=False if exposed_draft else None,
    )


def draft_isolation(before_exit, exit_samples, switched):
    # Ending a consultation may itself clear drafts before logout.
    states = [*exit_samples, *switched]
    if any(s.get("draft") is True for s in states):
        return False
    if before_exit.get("draft") is not True or len(exit_samples) != 4 or len(switched) < 2:
        return None
    return True if all(s.get("loaded") is True and s.get("draft") is False for s in states) else None


def in_flight_draft_trace(active_before_end, before_logout, exit_samples, switched):
    """Track sanitized draft lifecycle across end -> logout -> account switch."""
    active_bound = active_before_end.get("draft") is True
    present_at_logout = before_logout.get("draft") is True
    exit_leaks = [i for i, s in enumerate(exit_samples) if s.get("draft") is True]
    switch_leaks = [i for i, s in enumerate(switched) if s.get("draft") is True]
    return {
        "active_draft_bound": active_bound,
        "cleared_by_end": active_bound and before_logout.get("draft") is False,
        "present_at_logout": present_at_logout,
        "exit_leak_samples": exit_leaks,
        "switch_leak_samples": switch_leaks,
        "observed_across_logout": draft_isolation(before_logout, exit_samples, switched) is True,
    }


def isolation_trace(old, current, independent, sent, browser):
    """A queue preview does not prove that the private transcript was open."""

    def ready(s):
        return s.get("loaded") is True and s.get("authenticated") is True and s.get("login") is False

    complete = ready(current) and ready(independent) and bool(old) and all(s.get("loaded") is True for s in old)
    delivered = sent and any(s.get("late_panel") is True for s in old)
    return {
        "paired_control": complete,
        "old_tab_late_transcript": bool(delivered),
        "old_tab_late_queue": sent and any(s.get("late_queue") is True for s in old),
        "independent_late_transcript": independent.get("late_panel") if ready(independent) else None,
        "new_tab_late_transcript": current.get("late_panel") if ready(current) else None,
        "exclusive_old_tab_delivery": bool(
            delivered and current.get("late_panel") is False and independent.get("late_panel") is False
        )
        if complete and sent
        else None,
        "notification_probe": browser,
    }


def control_history(samples):
    """Never turn a transient delivery or a signed-out control into a clean comparison."""
    if not samples:
        return {}
    history = dict(samples[-1])
    history["loaded"] = all(s.get("loaded") is True and s.get("late_panel") is not None for s in samples)
    history["authenticated"] = all(s.get("authenticated") is True and s.get("login") is False for s in samples)
    for name in ("reply", "alert", "late_panel"):
        history[name] = any(s.get(name) is True for s in samples)
    return history


async def privacy(lab, a, b, accounts):
    counts = [await tabs(actor) for actor in (a, b)]
    if not all(c and c[-1] == 0 for c in counts):
        lab.missing("RBA-08", "未确认两个临时坐席空闲，不换号", "BLOCKED_RESOURCE")
        return
    from app.services.eval.care_logout import DeliveryProbe, sample_logout

    probe = DeliveryProbe()
    async with sessions(lab, a, b) as create, tab(a, on_socket=probe.attach) as old:
        visitor, tag, _ = await create(a, "privacy")
        await old.pick(tag)
        await old.guard(tag)
        markers = [tag + "-reply", tag + "-draft", tag + "-after-exit"]
        reply, draft, late = markers
        await a.say(tag, reply)
        if reply not in await settled(lambda: messages(visitor), reply):
            raise ValueError("reply not bound")
        await old.guard(tag)
        await field(old.panel).fill(draft)
        await old.panel.get_by_text(reply, exact=True).first.wait_for()
        before = await private_surface(old.staff, markers)
        if not before["draft"] or not before["panel"]:
            raise ValueError("unbound prior tab")
        await a.end(tag)
        before_exit = await private_surface(old.staff, markers)
        page = a.staff
        try:
            await button(page, "退出登录").first.click()
            password = page.locator("input[type=password]:visible")
            await password.wait_for()
            if not page.url.startswith(PORTAL + "staff/") or await password.count() != 1:
                raise ValueError("unknown login page")
            probe.logged_out = True
            samples, times = await sample_logout(lab, old.staff, markers, private_surface)
            initial, *signed_out = samples
            first_ms = times[0]
            times = times[1:]
            exit_trace = logout_trace(samples)
            from app.services.eval.care_notifications import classify_notice_channel, notices

            try:
                control = await private_surface(b.staff, markers)
                async with notices([old.staff], late) as read_notices:
                    if hasattr(read_notices, "mark"):
                        await read_notices.mark("after_logout")
                    await page.bring_to_front()
                    if not page.url.startswith(PORTAL + "staff/") or not await password.is_visible():
                        raise ValueError("login state changed")
                    await page.locator("input:visible").first.fill(accounts[1][0])
                    await password.fill(accounts[1][1])
                    await password.press("Enter")
                    await button(page, "退出登录").first.wait_for()
                    await asyncio.sleep(1)
                    await old.staff.bring_to_front()
                    switched = [await private_surface(p, markers) for p in (page, old.staff)]
                    sent = False
                    controls = []
                    from app.services.eval.care_journey import HAND

                    hand = visitor.get_by_role("button", name=HAND)
                    if await hand.count() == 1 and await hand.is_visible() and not await field(visitor).input_value():
                        probe.bind(late)
                        await send(visitor, late)
                        sent = (await settled(lambda: messages(visitor), late)).count(late) == 1
                        for pause in (0.3, 0.9, 1.2):
                            await asyncio.sleep(pause)
                            current, previous, independent = await asyncio.gather(
                                *(private_surface(p, markers) for p in (page, old.staff, b.staff))
                            )
                            switched.extend([current, previous])
                            controls.append(independent)
                    if hasattr(read_notices, "mark"):
                        await read_notices.mark("after_switch")
                    notice_data = await read_notices()
                    peer_after = control_history(controls) if controls else await private_surface(b.staff, markers)
                    trace = isolation_trace(
                        switched[3::2], control_history(switched[2::2]), peer_after, sent, notice_data
                    )
            except BaseException:
                if any(s["reply"] or s["draft"] for s in samples):
                    assess(
                        lab,
                        "RBA-08",
                        dict(
                            旧页签隔离=False if any(s["reply"] for s in samples) else None,
                            草稿隔离=False if any(s["draft"] for s in samples) else None,
                        ),
                        details={
                            "before_exit": before_exit,
                            "initial_exit": initial,
                            "login_to_first_sample_ms": first_ms,
                            "logout_trace": exit_trace,
                            "signed_out": signed_out,
                            "sample_ms": times,
                            "visible_after_logout": any(s["reply"] for s in samples),
                            "old_tab_transport": probe.counts(),
                            "switch_incomplete": True,
                        },
                        reason="已确认退出后仍有测试内容，后续换号采样中断",
                    )
                raise
            # A single late sample can otherwise hide an earlier disclosure.
            facts = privacy_facts(before, [initial, *signed_out], switched, peer_after, sent)
            if not trace["paired_control"] and facts["旧通知无泄露"] is False:
                facts["旧通知无泄露"] = None
            if trace["exclusive_old_tab_delivery"] is True:
                facts["旧页签隔离"] = False
            elif probe.previous_hits or not exit_trace["complete"] or not sent or not trace["paired_control"]:
                if facts["旧页签隔离"] is True:
                    facts["旧页签隔离"] = None
            facts["草稿隔离"] = draft_isolation(before_exit, [initial, *signed_out], switched)
            draft_trace = in_flight_draft_trace(before, before_exit, [initial, *signed_out], switched)
            notice_channel = classify_notice_channel(trace.get("notification_probe"))
            assess(
                lab,
                "RBA-08",
                facts,
                details={
                    "tabs": 2,
                    "switched": True,
                    "old_tab_transport": probe.counts(),
                    "active_baseline": before,
                    "before_exit": before_exit,
                    "in_flight_draft": draft_trace,
                    "notification_channel": notice_channel,
                    "post_switch_control": peer_after,
                    "paired_samples": controls,
                    "login_to_first_sample_ms": first_ms,
                    "logout_trace": exit_trace,
                    "exposure": trace,
                    "initial_exit": initial,
                    "sample_ms": times,
                    "visible_after_logout": any(s["reply"] for s in [initial, *signed_out]),
                    "draft_hits": sum(s["draft"] for s in [initial, *signed_out, *switched]),
                    "notification_scope": "browser_tabs_and_page_notification_requests",
                    "visible_after_switch": any(s["reply"] for s in switched),
                    "signed_out": signed_out,
                    "after_switch": switched,
                    "independent_b": control,
                    "post_exit_delivery": sent,
                },
                reason=(
                    "退出并换号后，旧页聊天正文显示新发标记，新页和独立乙坐席同期正文未见，按 P0 阻断"
                    if trace["exclusive_old_tab_delivery"] is True
                    else "登录框出现后，旧页签仍显示本轮测试回复正文，按 P0 阻断"
                    if exit_trace["transcript_samples"]
                    else "已分开记录退出、换号和独立乙坐席可见性。系统通知中心及在途草稿需独立复核"
                ),
            )
        finally:
            await page.context.close()
            await a.login(*accounts[0])
            if not await button(b.staff, "退出登录").first.is_visible():
                await b.staff.context.close()
                await b.login(*accounts[1])
