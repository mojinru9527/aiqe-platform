"""Isolated temporary seat tabs, using only the identities assigned to this project."""

import asyncio
import re
import time

from app.services.eval.care_competition import active, sessions, tab, tabs, transfer
from app.services.eval.care_events import count, observe, same
from app.services.eval.care_journey import button, field, messages, send, settled
from app.services.eval.care_seats import can_reply


def stale_notice_audit(transfer_check, *, switch_check=None, notification_channel=None):
    """Aggregate transfer and optional logout/switch stale-notice checks without conflating channels."""
    channel = notification_channel if isinstance(notification_channel, dict) else {}
    transfer_ok = (
        transfer_check.get("still_owner") is True
        and transfer_check.get("blocked") is True
        and transfer_check.get("hidden") is True
        and (transfer_check.get("selected") is True or transfer_check.get("denied") is True)
    )
    switch_ok = None
    if isinstance(switch_check, dict):
        switch_ok = (
            switch_check.get("reauthenticated") is True
            and switch_check.get("blocked") is True
            and switch_check.get("hidden") is True
        )
    return {
        "transfer_permission_revoked": transfer_ok,
        "switch_permission_revoked": switch_ok,
        "system_notification_verified": channel.get("system_notification_verified") is True,
        "dom_toast_clicked": channel.get("dom_toast_clicked") is True,
        "channel": channel.get("channel", "none"),
    }


async def stale_notice(lab, a, b):
    async with sessions(lab, a, b) as create, tab(a) as other:
        guest, tag, _key = await create(a, "notice")
        _, control, _ = await create(a, "focus")
        await other.pick(control)
        await other.guard(control)
        await a.guard(control)
        note = tag + "-1"
        # Keep the receiving tab away from the conversation. Deliberately avoid matching inbox rows.
        await other.staff.bring_to_front()
        if await other.panel.is_visible() and tag in await other.panel.inner_text():
            lab.missing("NTF-02", "通知接收页已经打开目标会话，不将当前会话当成提醒")
            return
        alert = other.staff.locator(
            "[role=alert]:visible,[role=status]:visible,[class*=notification i]:visible,"
            "[class*=toast i]:visible,[aria-live=polite]:visible,[aria-live=assertive]:visible,"
            "[class*=snackbar i]:visible,[data-sonner-toast]:visible,[role=alertdialog]:visible"
        ).filter(has_text=note)
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        # Capture short-lived alerts before waiting for the visitor acknowledgement.
        async def capture():
            try:
                await alert.first.wait_for(timeout=6000)
                return await alert.element_handle(timeout=1200) if await alert.count() == 1 else None
            except PlaywrightTimeout:
                return None

        from app.services.eval.care_notifications import classify_notice_channel, notices

        async with notices([a.staff, other.staff], note) as read:
            waiter = asyncio.create_task(capture())
            try:
                await send(guest, note)
                handle = await waiter
            finally:
                if not waiter.done():
                    waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            if hasattr(read, "mark"):
                await read.mark("before_transfer")
            delivery = await read()
        if (await settled(lambda: messages(guest), note)).count(note) != 1:
            raise ValueError("notice source not bound")
        if not handle or not await handle.is_visible():
            channel = classify_notice_channel(delivery, dom_toast_clicked=False)
            observe(
                lab,
                "NTF-02",
                {},
                details={
                    "notification_probe": delivery,
                    "notification_channel": channel,
                    "visitor_ack": True,
                },
                reason="已观测浏览器通知请求，缺少可验证的系统点击"
                if delivery["matched"]
                else "两个标签均已定位到另一访客，未捕获绑定本轮原文的可点击提醒",
            )
            return
        if await alert.count() != 1 or await handle.evaluate(
            "e=>!!e.closest('article,section.agent-chat,a.queue-item')||e.querySelectorAll('button,a,[role=button]').length>1"
        ):
            raise ValueError("ambiguous notification")
        await a.pick(tag)
        await transfer(a, b, tag)
        if not handle or not await handle.is_visible() or note not in await handle.inner_text():
            lab.missing("NTF-02", "原通知已消失，无法验证点击后的权限校验")
            return
        if await handle.evaluate("e=>!!e.closest('article,section.agent-chat,a.queue-item')||!e.isConnected"):
            raise ValueError("notification changed")
        await handle.click(timeout=2500)
        await asyncio.sleep(0.8)
        # Do not send a message to test the denial.
        selected = await other.panel.is_visible() and tag in await other.panel.inner_text()
        denied = await other.staff.get_by_text(re.compile("无权|已转接|已由其他客服|无权限")).first.is_visible()
        blocked = not await can_reply(other) if selected else denied
        hidden = note not in await other.staff.locator("body").inner_text()
        await b.guard(tag)
        still_owner = await active(b, tag)
        channel = classify_notice_channel(delivery, dom_toast_clicked=True)
        audit = stale_notice_audit(
            dict(still_owner=still_owner, selected=selected, denied=denied, blocked=blocked, hidden=hidden),
            notification_channel=channel,
        )
        observe(
            lab,
            "NTF-02",
            dict(
                旧提醒重校验=count(int(still_owner and (selected or denied))) if selected or denied else None,
                无旧权限=count(int(blocked)) if selected or denied else None,
                无私聊泄露=count(int(not hidden), 0) if denied or selected else None,
            ),
            details={
                "bound_notice": True,
                "transfer_confirmed": still_owner,
                "notification_probe": delivery,
                "notification_channel": channel,
                "permission_audit": audit,
            },
        )
        await b.end(tag)


async def one_operator(lab, a, b, account):
    async def presence():
        # A unique rendered team row is required. Repeated inbox badges are not team membership.
        if await toggle.count() != 1 or await toggle.get_attribute("aria-expanded") != "true":
            return None
        # The live team panel renders a name and a status, with the login in a sibling line.
        # Match the exact assigned identity, never the aggregate team count.
        return await b.staff.evaluate(
            r"""account=>{
            const hits=[];
            for(const name of document.querySelectorAll("strong")){
                const row=name.parentElement, card=row?.parentElement;
                if(!name.offsetWidth||!card)continue;
                const labels=[name,...card.querySelectorAll(':scope > p')];
                if(!labels.some(n=>n.innerText.trim().toLowerCase()===account.toLowerCase()))continue;
                const status=[...row.querySelectorAll(':scope > span')]
                    .filter(n=>n.offsetWidth&&/^(在线|离线|online|offline)$/i.test(n.innerText.trim()));
                if(status.length===1)hits.push(/^(在线|online)$/i.test(status[0].innerText.trim()));
            }
            return [hits.length,hits.filter(Boolean).length];
        }""",
            a.operator,
        )

    mine = await tabs(a)
    if not mine or mine[-1]:
        lab.missing("NTF-03", "临时甲坐席未确认空闲，未关闭标签", "BLOCKED_RESOURCE")
        return
    toggle = b.staff.get_by_role("button", name=re.compile("团队|在线坐席"))
    baseline = await presence()
    if await toggle.count() == 1 and await toggle.get_attribute("aria-expanded") == "false":
        await toggle.click()
        for _ in range(5):
            await asyncio.sleep(0.3)
            baseline = await presence()
            if baseline == [1, 1]:
                break
    if baseline != [1, 1]:
        lab.missing("NTF-03", "未取得临时甲坐席唯一在线的团队行")
        return
    async with tab(a):
        await asyncio.sleep(1)
        both = await presence()
    await asyncio.sleep(0.6)
    single = await presence()
    if await tabs(a) != mine:
        lab.missing("NTF-03", "接待数量变化，未关闭最后一个标签", "BLOCKED_RESOURCE")
        return
    start = time.perf_counter()
    await a.staff.context.close()
    delay = None
    try:
        samples = []
        for i in range(98):
            await asyncio.sleep(0.9)
            if i % 5 == 4 and await toggle.count() == 1:
                # Re-open the panel to refresh deployments that do not stream presence.
                if await toggle.get_attribute("aria-expanded") == "true":
                    await toggle.click()
                if await toggle.get_attribute("aria-expanded") == "false":
                    await toggle.click()
                    await asyncio.sleep(0.4)
            seen = await presence()
            ms = round((time.perf_counter() - start) * 1000)
            if not samples or samples[-1][1] != seen:
                samples.append([ms, seen])
            if seen == [1, 0] and await presence() == [1, 0]:
                delay = ms
                break
    finally:
        await a.login(*account)
    after = await presence()
    before_refresh = after
    for i in range(24):
        if after == [1, 1]:
            break
        if i % 5 == 0 and await toggle.count() == 1:
            if await toggle.get_attribute("aria-expanded") == "true":
                await toggle.click()
            if await toggle.get_attribute("aria-expanded") == "false":
                await toggle.click()
        await asyncio.sleep(0.6)
        after = await presence()
    restored = await tabs(a)
    observe(
        lab,
        "NTF-03",
        dict(
            团队去重=same([baseline, both, single], [[1, 1]] * 3),
            离线延迟=["present", [delay]] if delay else None,
            重登分配唯一=same([after, restored[-1]], [[1, 1], 0]) if restored else None,
        ),
        details={
            "offline_ms": delay,
            "presence_changes": samples,
            "counts": [baseline, both, single, after],
            "before_refresh": before_refresh,
        },
    )


async def disconnected(lab, a, b, account):
    async with sessions(lab, a, b) as create:
        left, x, k = await create(a, "depart")
        right, y, j = await create(b, "resume")
        if not k or not j or k == j or not await active(a, x) or not await active(b, y):
            raise ValueError("unbound visitors")
        if not all(v and v[-1] == 1 for v in [await tabs(a), await tabs(b)]):
            lab.missing("SEAT-17", "坐席有额外会话或无法独立确认计数，不执行退出", "BLOCKED_RESOURCE")
            return
        ok = y + "-confirmed"
        pending = y + "-unconfirmed"
        await b.say(y, ok)
        if ok not in await settled(lambda: messages(right), ok) or await field(b.panel).input_value():
            raise ValueError("unconfirmed baseline")
        await button(a.staff, "退出登录").first.click()
        try:
            await a.staff.locator("input[type=password]").first.wait_for()
            try:
                await b.staff.context.set_offline(True)
                await asyncio.sleep(1)
                if not await b.staff.evaluate("navigator.onLine===false"):
                    raise ValueError("offline")
                await b.guard(y)
                await send(b.panel, pending)
                pending_visible = (
                    await b.panel.locator("article")
                    .filter(has_text=pending)
                    .filter(has_text=re.compile("未发送|发送中|待发|失败|重试"))
                    .count()
                )
                delivered_offline = pending in await messages(right)
                retained = await field(b.panel).input_value() == pending
                await send(left, x + "-tail")
                await send(right, y + "-tail")
            finally:
                await b.staff.context.set_offline(False)
            old = await a.staff.locator("textarea:visible").count()
            await b.guard(y)
            rows = await settled(lambda: messages(b.panel), y + "-tail")
        finally:
            await a.staff.context.close()
            await a.login(*account)
        from app.services.eval.care_competition import resolve

        owner = await resolve((a, b), x, k)
        if not owner:
            lab.missing("SEAT-17", "退出后未确认回队处理权，保留清理告警")
            return
        other = await settled(lambda: messages(owner.panel), x + "-tail")
        observe(
            lab,
            "SEAT-17",
            dict(
                未确认可辨=count(int(bool(pending_visible or retained)))
                if not delivered_offline and (pending in await messages(right) or pending_visible or retained)
                else None,
                确认可恢复=count(rows.count(ok)),
                留言隔离=same(
                    [
                        rows.count(y + "-tail"),
                        other.count(x + "-tail"),
                        sum(x in r for r in rows),
                        sum(y in r for r in other),
                    ],
                    [1, 1, 0, 0],
                ),
                旧页无权=count(old, 0),
            ),
            details={"distinct_visitors": k != j, "delivered_offline": delivered_offline, "retained": retained},
        )
        await owner.end(x)
        await b.pick(y)
        await b.end(y)
