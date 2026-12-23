"""Two owned member conversations. Return only comparisons and counts to the report."""

import asyncio

from app.services.eval.care_journey import button, field, messages, conversation_marker
from app.services.eval.care_members import identity
from app.services.eval.care_readouts import UNREAD
from app.services.eval.care_competition import active


async def sample(lab, marker, foreign):
    await lab.guard(marker)
    user = await identity(lab)
    if not user["logged"] or not user["uid"] or not user["owner"] or not await active(lab, marker):
        raise ValueError("unconfirmed member seat")
    photos = await lab.staff.locator("aside.user-info:visible img").evaluate_all(
        """es=>{
        const shown=es.filter(e=>e.getClientRects().length&&e.offsetHeight&&e.offsetWidth&&
            getComputedStyle(e).visibility==='visible'&&!e.closest('[aria-hidden=true],[hidden]'));
        return {total:es.length,visible:shown.length,
            sources:shown.filter(e=>e.complete&&e.naturalWidth).map(e=>e.currentSrc).filter(Boolean)}
        }"""
    )
    avatar = photos["sources"]
    row = lab.staff.locator("a.queue-item:visible,button.queue-item:visible").filter(
        has=lab.staff.get_by_text(conversation_marker(marker))
    )
    summary = None
    if await row.count() == 1:
        if not avatar:
            avatar = await row.evaluate(r"""e=>{
                const nodes=[...e.querySelectorAll('img,[class*=avatar],[aria-label*=头像]')]
                    .filter(n=>n.offsetWidth && n.offsetHeight);
                return nodes.filter(n=>getComputedStyle(n).visibility!=='hidden').map(n=>{
                    if(n.tagName==='IMG')return n.complete&&n.naturalWidth?n.currentSrc:'';
                    if(n.querySelector("img"))return '';
                    const bg=getComputedStyle(n).backgroundImage;
                    if(/^url\(/.test(bg))return bg;
                    return n.innerText.trim()
                }).filter(Boolean)
            }""")
        summary = await row.evaluate(
            "(e,tag)=>({foreign:e.innerText.includes(tag),unread:(" + UNREAD + ")(e)})", foreign
        )
    return dict(
        uid=user["uid"],
        avatar=avatar,
        image_nodes=[photos["total"], photos["visible"], len(photos["sources"])],
        summary=summary,
        draft=foreign in await field(lab.panel).input_value(),
        body=any(foreign in s for s in await messages(lab.panel)),
    )


def compare_rows(a, b, c):
    distinct = bool(a["uid"] and b["uid"] and a["uid"] != b["uid"] == c["uid"])
    photos = [r["avatar"] for r in (a, b, c)]
    eligible = all(len(p) == 1 for p in photos) and photos[0] != photos[1]
    rows = [r["summary"] for r in (b, c)]
    return dict(
        distinct=distinct,
        avatar_counts=list(map(len, photos)),
        profile_images=[r.get("image_nodes") for r in (a, b, c)],
        avatar_stable=photos[1] == photos[2] if eligible else None,
        summary_clean=not any(r["foreign"] for r in rows) if all(rows) else None,
        unread=[r["unread"] if r else None for r in rows],
        draft_clean=not (b["draft"] or c["draft"]),
        body_clean=not (b["body"] or c["body"]),
    )


async def exchange(lab, tag, other, late, evaluate=None):
    """The caller has just requested service for the second synthetic conversation."""
    try:
        await asyncio.sleep(0.9)
        await lab.pick(other)
        await lab.take(other)
        await asyncio.sleep(0.5)
        before = await sample(lab, other, tag)
        await lab.pick(tag)
        owner = await sample(lab, tag, other)
        if before["uid"] == owner["uid"]:
            raise ValueError("not two members")

        async def deliver():
            await lab.pick(tag)
            await lab.say(tag, late)

        async def control(marker):
            await lab.pick(other)
            await lab.say(other, marker)

        pair = None
        diagnostic = {}
        if evaluate:
            from app.services.eval.care_readouts import counter_pair

            pair = await counter_pair(evaluate, control, other + "-control", deliver, evidence=diagnostic)
        else:
            await lab.say(tag, late)
        await asyncio.sleep(1)
        await lab.pick(other)
        after = await sample(lab, other, tag)
        return {**compare_rows(owner, before, after), "client_control": pair, "counter_probe": diagnostic}
    finally:
        try:
            if other in lab.opened:
                await lab.pick(other)
                if await button(lab.staff, "接手会话").first.is_visible():
                    await lab.take(other)
                await lab.end(other)
        finally:
            if tag in lab.opened:
                await lab.pick(tag)


def isolation_count(foreign, control):
    """A directly seen foreign marker is conclusive even if a separate counter is unavailable."""
    from app.services.eval.care_events import count

    if type(foreign) is not int or foreign < 0:
        return None
    if foreign or control is False:
        return count(foreign + int(control is False), 0)
    return count(0, 0) if control is True else None


def isolation(row):
    if not row:
        return None
    facts = [row.get(k) for k in ("distinct", "avatar_stable", "summary_clean", "draft_clean", "body_clean")]
    if False in facts:
        return False
    values = row.get("unread")
    if not (isinstance(values, list) and len(values) == 2 and all(type(v) is int and v >= 0 for v in values)):
        return None
    if values[0] != values[1]:
        return False
    return True if all(v is True for v in facts) else None
