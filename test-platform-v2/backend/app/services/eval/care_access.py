"""Shared Test5. Inspect self-management without submission, and isolate visitor errors."""

import asyncio
import re

from app.services.eval.care import PORTAL
from app.services.eval.care_chat import queue, reload
from app.services.eval.care_journey import field, guest, messages, send
from app.services.eval.care_matrix import assess
from app.services.eval.care_retest import DIALOG
from app.services.eval.care_timing import Wire


async def self_management(lab, page):
    if not page.url.startswith(PORTAL + "staff/accounts/") or not lab.operator:
        raise ValueError("unbound account")

    # Refuse every mutation even if an action stops showing a confirmation in a future build.
    async def readonly(route):
        if route.request.method in {"GET", "HEAD", "OPTIONS"}:
            await route.continue_()
        else:
            await route.abort()

    await page.route("**/*", readonly)
    await page.locator("tbody tr").first.wait_for()
    rows = page.locator("tbody tr").filter(
        has_text=re.compile(r"(?<![\w.-])" + re.escape(lab.operator) + r"(?![\w.-])")
    )
    if await rows.count() != 1:
        lab.missing("ACC-14", "无法唯一定位管理员本人，未操作账号", "BLOCKED_PERMISSION")
        return
    observed = []
    for label in ("降为普通坐席", "设为普通坐席", "停用", "重置密码"):
        control = rows.get_by_role("button", name=label, exact=True)
        if await control.count() != 1 or not await control.is_enabled():
            continue
        await control.click()
        dialog = page.locator(DIALOG)
        await dialog.wait_for()
        text = await dialog.inner_text()
        observed.append([lab.operator in text, bool(re.search("失效|下线|退出|无法登录|不可登录|权限|重新登录", text))])
        await page.keyboard.press("Escape")
        await dialog.wait_for(state="hidden")
    assess(
        lab,
        "ACC-14",
        dict(
            目标明确=all(o[0] for o in observed) if observed else None,
            后果明确=all(o[1] for o in observed) if observed else None,
        ),
        details={"confirmations": len(observed), "submitted": False},
        reason="共享 Test5 只检查本人确认框并取消，未执行降权、停用或重置",
        category="BLOCKED_PERMISSION",
    )


async def screen_reader_phase_snapshot(page, phase: str) -> dict:
    """Capture live-region announcement nodes and focus accessibility metadata per phase."""
    try:
        data = await page.evaluate(
            """phase=>{
            const liveNodes=[...document.querySelectorAll('[aria-live],[role=status],[role=alert],[role=log]')]
              .filter(e=>!e.closest('[aria-hidden=true],[inert],[aria-live=off]')
                &&getComputedStyle(e).visibility!=='hidden'&&e.getClientRects().length>0);
            const active=document.activeElement;
            const describedBy=(active?.getAttribute('aria-describedby')||'').split(/\\s+/).filter(Boolean);
            const errMsg=(active?.getAttribute('aria-errormessage')||'').split(/\\s+/).filter(Boolean);
            return {
                phase,
                live_region_count:liveNodes.length,
                nonempty_live_regions:liveNodes.filter(e=>(e.textContent||'').trim().length>0).length,
                alert_region_count:liveNodes.filter(e=>e.getAttribute('role')==='alert'||e.getAttribute('aria-live')==='assertive').length,
                focus_tag:active?active.tagName.toLowerCase():null,
                focus_aria_invalid:active?.getAttribute('aria-invalid')==='true',
                focus_error_refs:describedBy.length+errMsg.length,
            };
        }""",
            phase,
        )
        return data if isinstance(data, dict) else {"phase": phase, "unreadable": True}
    except Exception:
        return {"phase": phase, "unreadable": True}


def evaluate_screen_reader_receipt(phase_snapshots: dict, *, os_transcript: dict | None = None) -> dict:
    """Combine phase AX/live-region evidence with optional OS screen-reader transcript.

    Never certifies OS screen-reader speech from DOM/CDP snapshots alone, and never
    masks existing queue-perception or error-association failures.
    """
    required_phases = ("queue", "error", "correction")
    phases_captured = [p for p in required_phases if isinstance(phase_snapshots.get(p), dict)]
    transcript = os_transcript if isinstance(os_transcript, dict) else {}
    os_phases = {
        p: bool(transcript.get(p) and transcript.get("engine") in ("nvda", "voiceover", "narrator", "orca"))
        for p in required_phases
    }
    os_sr_verified = all(os_phases.values()) and transcript.get("os_sr_verified") is True
    return {
        "phases_captured": phases_captured,
        "all_phases_captured": len(phases_captured) == 3,
        "os_sr_engine": transcript.get("engine"),
        "os_sr_phases": os_phases,
        "os_sr_verified": os_sr_verified,
        "receipt_verdict": True if os_sr_verified else None,
        "snapshots": {p: phase_snapshots[p] for p in phases_captured},
    }


async def accessible(lab):
    from app.services.eval.care_live import CARE

    page = await guest(lab.browser)
    tag = lab.tag + "-aria"
    try:
        wire = Wire()
        await page.route_web_socket(re.compile("^" + re.escape(CARE) + r"(?:\?.*)?$"), wire.attach)
        await reload(page)
        await send(page, tag)
        status_script = r"""()=>{
          const waiting=/等待人工|排队|等待接入|waiting for (an? )?(human|agent)|in (the )?queue/i;
          const nodes=[...document.querySelectorAll('[role],[aria-live]')].filter(e=>{
            const live=e.getAttribute('aria-live'),role=e.getAttribute('role');
            const enabled=live?['polite','assertive'].includes(live):['log','status','alert'].includes(role);
            return enabled&&!e.closest('[aria-hidden=true],[inert],[aria-live=off]')
                &&getComputedStyle(e).visibility!=='hidden'&&e.getClientRects().length>0;
          });
          return {waiting:waiting.test(document.body.innerText),live:nodes.length,
            matches:nodes.filter(e=>waiting.test(e.textContent)).length}
        }"""
        initial = await page.evaluate(status_script)
        await queue(lab, page, tag)
        samples = []
        for _ in range(3):
            samples.append(await page.evaluate(status_script))
            await asyncio.sleep(0.35)
        sr_phases = {"queue": await screen_reader_phase_snapshot(page, "queue")}
        live = queue_signal(initial, samples)
        await lab.pick(tag)
        await lab.take(tag)
        limited = wire.limit = tag + "-limit"
        error_script = r"""e=>{
          const error=/重试|频繁|分钟|稍后|wait before sending|try again|rate.limit/i;
          const ids=['aria-errormessage','aria-describedby']
            .flatMap(a=>(e.getAttribute(a)||'').split(/\s+/)).filter(Boolean);
          const linked=ids.some(id=>{const el=document.getElementById(id);
            return el&&error.test(el.textContent)});
          return {hint:error.test(document.body.innerText),references:ids.length,
            linked:linked||(!e.validity.valid&&!!e.validationMessage),
            focused:document.activeElement===e,invalid:e.getAttribute('aria-invalid')==='true'}
        }"""
        before = await field(page).evaluate(error_script)
        await send(page, limited)
        errors = []
        for _ in range(3):
            errors.append(await field(page).evaluate(error_script))
            await asyncio.sleep(0.3)
        sr_phases["error"] = await screen_reader_phase_snapshot(page, "error")
        await lab.guard(tag)
        if wire.limit or limited in await messages(lab.panel):
            raise ValueError("no local rate limit")
        linked, focused = error_signal(before, errors)
        box = field(page)
        corrected = None
        if await box.is_editable() and await box.input_value() in ("", limited):
            await box.fill(tag + "-corrected")
            corrected = await box.evaluate(error_script)
            sr_phases["correction"] = await screen_reader_phase_snapshot(page, "correction")
            await box.fill("")
        sr_audit = evaluate_screen_reader_receipt(sr_phases)
        assess(
            lab,
            "UX-02",
            dict(排队可感知=live, 错误关联=linked, 焦点保留=focused, 读屏回执=sr_audit["receipt_verdict"]),
            details={
                "local_rate_limit": True,
                "initial_queue": initial,
                "queue_samples": samples,
                "before_error": before,
                "error_samples": errors,
                "after_edit": corrected,
                "screen_reader_audit": sr_audit,
            },
            reason="单页注入限频，保留排队感知及错误关联实测结果，已补三阶段无障碍树证据，系统读屏播报需真实读屏引擎回执",
        )
    finally:
        if tag in lab.opened:
            await lab.finish_guests()
        await page.context.close()


def queue_signal(before, samples):
    if before["waiting"] or before["matches"] or len(samples) < 3:
        return None
    observed = [s for s in samples if s["waiting"]]
    if any(s["matches"] for s in observed):
        return True
    return False if len(observed) == len(samples) else None


def error_signal(before, samples):
    visible = [s for s in samples if s["hint"]]
    if before["hint"] or not visible or len(samples) < 3:
        return None, None
    linked = True if any(s["linked"] for s in visible) else False if len(visible) == len(samples) else None
    return linked, all(s["focused"] for s in visible)
