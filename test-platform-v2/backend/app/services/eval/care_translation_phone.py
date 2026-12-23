"""TR-25. The first browser closes before the reply. The second must be the leased phone."""

import asyncio
import json

from app.services.eval.care_archive import owned_history
from app.services.eval.care_cross import peer
from app.services.eval.care_journey import HAND, field, send
from app.services.eval.care_members import identity
from app.services.eval.care_translate import PAIRS
from app.services.eval.care_translation_flows import confirm, preview, translate


async def recover(lab, client, tag, details, account, operator, login, logout, reopen, chat):
    _, _, word, _, draft, _, _ = PAIRS["TR-08"]

    async def prepare():
        ctx, first = await peer(lab, account, 1380)
        try:
            hand = first.get_by_role("button", name=HAND).first
            if not await hand.is_visible() or await field(first).input_value():
                raise ValueError("busy")
            await send(first, tag)
            lab.opened[tag] = ""
            await hand.click()
            await lab.pick(tag)
            await lab.take(tag)
            if not (await identity(lab))["logged"]:
                raise ValueError("not a member")
            await send(first, word)
            await lab.panel.locator("article").filter(has_text=word).last.wait_for()
        finally:
            await ctx.close()
        incoming = await translate(lab, tag, word)
        output = await preview(lab, tag, draft, "孟加拉语")
        await confirm(lab, tag, output)
        return incoming, output

    incoming, output = await operator(prepare())

    async def transcript():
        state = await chat(
            "const [key,word,out,zh,draft]=" + json.dumps([tag, word, output, incoming, draft]) + ";"
            """const start=rows.findIndex(r=>r.includes(key));
            if(start<0||rows.filter(r=>r.includes(key)).length!==1)return null;
            const own=rows.slice(start+1);
            return [own.filter(r=>r.includes(word)).length,own.filter(r=>r.includes(out)).length,
                own.filter(r=>r.includes(zh)||r.includes(draft)).length,
                Number(own.findIndex(r=>r.includes(word))<own.findIndex(r=>r.includes(out)))];"""
        )
        if not state:
            raise ValueError("missing phone transcript")
        return state

    await login(account)
    await reopen()
    first = await transcript()
    if not await chat("""const lang=buttons.filter(e=>/^(English|বাংলা|简体中文|Language|语言)$/i.test(
        e.innerText.trim()||e.getAttribute('aria-label')||''));if(lang.length!==1)return false;
        lang[0].click();return true"""):
        raise ValueError("no language selector")
    await asyncio.sleep(0.5)
    if not await chat(
        "const en=buttons.filter(e=>/^English$/i.test(e.innerText.trim())&&"
        "!e.hasAttribute('aria-expanded')&&!/^(语言|Language) /i.test(e.getAttribute('aria-label')||'')"
        "&&!e.classList.contains('btn'));"
        "if(en.length!==1)return false;en[0].click();return true"
    ):
        raise ValueError("English target")
    await asyncio.sleep(0.6)
    await reopen()
    english = await chat(
        "return !!box&&(/^(?:type|enter|write|send) (?:a |your )?message/i.test(box.placeholder)||"
        "buttons.some(e=>/^English$/i.test(e.innerText.trim())))"
    )
    restored = await transcript()
    await operator(lab.end(tag))
    await logout()
    archive = await operator(owned_history(lab, tag, operator=lab.operator))
    archive_counts = None
    if archive and tag in archive["words"]:
        rows = archive["words"][archive["words"].index(tag) + 1 :]
        archive_counts = [rows.count(word), rows.count(output)]
    evidence = dict(
        details,
        source=word,
        draft=draft,
        incoming=incoming,
        preview=output,
        before=first,
        restored=restored,
        english=english,
        archive_counts=archive_counts,
        conversation=tag,
    )
    lab.record(
        "TR-25",
        client=client,
        details=evidence,
        离线恢复=first == [1, 1, 0, 1],
        跨端实收=restored == [1, 1, 0, 1] if english else None,
        归档一致=archive_counts == [1, 1] if archive_counts is not None else None,
        语义复核=None,
        reason="设备二与归档核对后需双语复核",
    )
    row = lab.rows.get(("TR-25", client))
    if row and row["outcome"] == "BLOCKED":
        row["gap"] = "NEEDS_REVIEW"
