"""One assigned member, two independent staff accounts and one leased Test5 phone."""

import os

from app.services.eval.care_competition import active, sessions, tabs
from app.services.eval.care_cross import peer, together
from app.services.eval.care_events import count, observe, project, same
from app.services.eval.care_journey import Lab, HAND, field, messages, send
from app.services.eval.care_members import identity
from app.services.eval.care_race import converge
from app.services.eval.care_seats import can_reply


def credentials(project, administrator):
    pair = [
        (os.getenv(f"QA_CARE_{name}_USER_{project}", ""), os.getenv(f"QA_CARE_{name}_PASSWORD_{project}", ""))
        for name in ("A", "B")
    ]
    names = {user.strip().casefold() for user, _ in pair}
    if len(names) != 2 or administrator.strip().casefold() in names or not all(u.strip() and p for u, p in pair):
        return None
    return pair


async def run(lab, client, tag, details, account, roles, phone, chat, submit, order):
    seats = []
    ctx = None
    try:
        for name, secret in roles:
            role = Lab(lab.es, {"care": {"scope": {"extended": False}, "journey": []}, "requested_clients": []}, {})
            role.tag = lab.tag
            role.browser = lab.browser
            seats.append(role)
            await role.login(name, secret)
            counters = await tabs(role)
            if not counters or counters[-1]:
                lab.missing("SEAT-15", "临时坐席未确认空闲", "BLOCKED_RESOURCE", client)
                return
        a, b = seats
        async with sessions(lab, a, b):
            ctx, pc = await peer(lab, account, 1380)
            target = pc.get_by_role("button", name=HAND).first
            if not await target.is_visible() or await field(pc).input_value():
                raise ValueError("member not idle")
            if not await phone(chat("return !!hand&&!!box&&!box.value")):
                raise ValueError("phone not idle")
            # Begin on the phone. The desktop peer can be refreshed without re-navigating a real phone.
            await phone(submit(tag))

            async def pc_rows():
                return project(await messages(pc), [tag])

            seen, stable = await converge(pc_rows, lambda v: v == [0])
            if not seen and await target.is_visible() and not await field(pc).input_value():
                await ctx.close()
                ctx, pc = await peer(lab, account, 1380)
                target = pc.get_by_role("button", name=HAND).first
                seen, stable = await converge(pc_rows, lambda v: v == [0])
            if stable != 3 or seen != [0] or await phone(order([tag])) != [0]:
                lab.missing("SEAT-15", "两端未关联同一条会员消息，未申请人工", "NEEDS_REVIEW", client)
                return
            if not await target.is_visible() or await field(pc).input_value():
                lab.missing("SEAT-15", "桌面端已非空闲，未申请人工", "BLOCKED_RESOURCE", client)
                return

            async def apply():
                if not await phone(chat("if(!hand||!box||box.value)return false;hand.click();return true")):
                    raise ValueError("unconfirmed handoff action")

            a.opened[tag] = ""
            span = await together(lambda: target.click(timeout=2500), apply)
            await a.pick(tag)
            await a.take(tag)
            if not (await identity(a))["logged"]:
                raise ValueError("not a member")
            marks = [tag + "-X", tag + "-Y"]
            await together(lambda: send(pc, marks[0]), lambda: phone(submit(marks[1])))
            b.opened[tag] = ""
            await b.pick(tag)
            await b.guard(tag)
            owner = await active(a, tag) and not await can_reply(b)

            async def read():
                await a.guard(tag)
                return [
                    project(await messages(pc), marks),
                    await phone(order(marks)),
                    project(await messages(a.panel), marks),
                ]

            rows, stable = await converge(read, lambda values: all(set(r) == {0, 1} for r in values))
            counts = [[row.count(i) for i in (0, 1)] for row in rows]
            observe(
                lab,
                "SEAT-15",
                dict(
                    双端申请=span,
                    单处理人=count(int(owner)),
                    消息可追溯=same(counts, [[1, 1]] * 3) if stable == 3 else None,
                ),
                client=client,
                details={**details, "conversation": tag, "member_bound": True, "roles": 2, "deliveries": counts},
            )
            if owner:
                b.opened.pop(tag, None)
                await a.end(tag)
    finally:
        for role in seats:
            if role.staff:
                try:
                    if role.opened:
                        lab.snapshot["unsafe"] = True
                    else:
                        await role.cleanup()
                finally:
                    if role.snapshot.get("unsafe"):
                        lab.snapshot["unsafe"] = True
                    await role.staff.context.close()
        if ctx:
            await ctx.close()
