"""Only this run's marker counts and comparisons leave the two accounts."""

import asyncio
import json

from app.services.eval.care_cross import peer
from app.services.eval.care_readouts import UNREAD, select_pair
from app.services.eval.care_events import count, observe
from app.services.eval.care_journey import messages, settled


async def switched(lab, client, tag, marker, details, account, chat, operator, stale=None):
    async def surface():
        result = await chat(
            "if(!box)return null;const tag=" + json.dumps(tag) + ",other=" + json.dumps(marker) + ";"
            """const select=s=>[...document.querySelectorAll(s)].filter(e=>e.offsetWidth);
            const unread=("""
            + UNREAD
            + """)(document.body);
            const summary=select('[class*=summary],[class*=preview]').map(e=>e.innerText);
            return {self:rows.filter(r=>r.includes(other)&&!r.includes(other+"-control")).length,
              old:Number(document.body.innerText.includes(tag)),
              draft:Number([box.value,...summary].some(s=>s.includes(tag))),
              unread,
              avatars:select('img[class*=avatar]').map(e=>e.currentSrc).filter(Boolean)}"""
        )
        if not result or result["self"] != 1:
            raise ValueError("B not bound")
        return result

    before = await surface()
    late = tag + "-delayed"
    from app.services.eval.care_inbox_switch import exchange, isolation, isolation_count

    desk = None
    if "INB-07" in getattr(lab, "spec", {}).get("journey", []) and not before["old"] and not before["draft"]:
        if await chat("return !!hand&&!!box&&!box.value"):
            lab.opened[marker] = ""
            if not await chat("if(!hand||!box||box.value)return false;hand.click();return true"):
                lab.opened.pop(marker, None)
                raise ValueError("B handoff unconfirmed")
            loop = asyncio.get_running_loop()

            async def evaluate(script):
                future = asyncio.run_coroutine_threadsafe(chat("return (" + script + ")()"), loop)
                return await asyncio.wrap_future(future)

            desk = await operator(exchange(lab, tag, marker, late, evaluate))
    if desk is None:
        await operator(lab.say(tag, late))

    async def check_owner():
        ctx, chat_a = await peer(lab, account)
        try:
            rows = await settled(lambda: messages(chat_a), late)
            avatars = await chat_a.locator("img[class*=avatar]:visible").evaluate_all(
                "es=>es.map(e=>e.currentSrc).filter(Boolean)"
            )
            return rows.count(late), avatars
        finally:
            await ctx.close()

    try:
        copies, avatars = await operator(check_owner())
    except Exception as exc:
        from app.services.eval.care_journey import issue

        # Independent, read-only A window. B must still be confirmed on the device below.
        copies, avatars = None, []
        details = {**details, "peer_failure": issue(exc)}
    await asyncio.sleep(0.6)
    after = await surface()
    unread = None
    pair = select_pair([before["unread"], after["unread"]], desk)
    if None not in pair:
        unread = count(abs(pair[1] - pair[0]), 0)
    details = {
        **details,
        "before_after_unread": pair,
        "client_control": (desk or {}).get("client_control"),
        "counter_probe": (desk or {}).get("counter_probe"),
        "owner_copies": copies,
        "avatar_counts": [len(avatars), len(before["avatars"]), len(after["avatars"])],
    }
    leaked = before["old"] + after["old"]
    draft = before["draft"] + after["draft"]
    observe(
        lab,
        "MC-08",
        dict(本人可见=count(after["self"]), 无旧正文=count(leaked, 0), 无旧摘要草稿=count(draft, 0), 无旧未读=unread),
        client=client,
        details=details,
    )
    verdict = isolation(desk)
    desk_evidence = {**details, "inbox_switch": desk}
    if desk:
        desk_evidence.update(before_after_unread=desk["unread"], avatar_counts=desk["avatar_counts"])
    observe(
        lab,
        "INB-07",
        dict(
            迟到回复归原人=count(copies) if copies is not None else None,
            换号无正文=count(leaked, 0),
            无草稿摘要头像=isolation_count(draft, verdict),
        ),
        client=client,
        details=desk_evidence,
    )

    if stale:
        script = (
            r"""(([tag,marker])=>{
            const box=document.querySelector('textarea');
            if(!box||!box.offsetWidth)return null;
            const summaries=[...document.querySelectorAll('[class*=summary],[class*=preview]')];
            return [Number(document.body.innerText.includes(marker)),
                Number(document.body.innerText.includes(tag)),
                Number([box.value,...summaries.map(e=>e.innerText)].some(s=>s.includes(tag)))];
        })("""
            + json.dumps([tag, marker])
            + ")"
        )
        result = await stale(script)
        if not result or not any(result):
            lab.missing("HOST-03", "旧页未重新绑定到本轮会员", client=client)
            return
        owner, old, summary = result
        observe(
            lab,
            "HOST-03",
            dict(
                旧页校验=count(owner),
                迟到隔离=isolation_count(old + leaked, True if copies == 1 else None),
                摘要草稿隔离=isolation_count(summary + draft, unread[1] == 0 if unread else None),
            ),
            client=client,
            details={**details, "prior_tab_bound": True, "owner_copies": copies},
        )
