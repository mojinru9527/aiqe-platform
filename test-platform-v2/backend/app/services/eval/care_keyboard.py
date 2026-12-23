"""Observe a real viewport and native focus without altering OS settings."""

import asyncio

from app.qa_agent.safari_care import FRAMES


async def keyboard(lab, client, details, evaluate, chat):
    point = await chat("""if(!box||box.value||!hand)return null;
        const r=box.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
        if(document.elementFromPoint(x,y)!==box)return null;
        return {x,y,n:rows.length}""")
    if not point:
        raise ValueError("no idle input")
    baseline = await evaluate(
        """(()=>{const f="""
        + FRAMES
        + """;
      if(f.length!==1||!visualViewport||visualViewport.scale!==1)return null;
      const r=f[0].getBoundingClientRect();
      return {x:r.x+f[0].clientLeft,y:r.y+f[0].clientTop,h:visualViewport.height}})()"""
    )
    tap = getattr(evaluate, "tap_field", None)
    if not tap or not baseline:
        lab.missing("NEXT-05", "缺少当前实机的原生输入操作通道", "BLOCKED_RESOURCE", client)
        return
    await tap(point["x"] + baseline["x"], point["y"] + baseline["y"])
    await asyncio.sleep(0.9)
    viewport = await evaluate(
        """(()=>{const frames="""
        + FRAMES
        + """;if(frames.length!==1)return null;const f=frames[0];
      return {offset:f.getBoundingClientRect().y+f.clientTop-visualViewport.offsetTop,h:visualViewport.height}})()"""
    )
    if viewport and baseline["h"] - viewport["h"] <= 80:
        # Allow for delayed iOS keyboard presentation, without replaying the tap.
        for _ in range(3):
            await asyncio.sleep(0.3)
            later = await evaluate(
                """(()=>{const frames="""
                + FRAMES
                + """;
                if(frames.length!==1||!visualViewport||document.visibilityState!=='visible')return null;
                const f=frames[0];return {offset:f.getBoundingClientRect().y+f.clientTop-visualViewport.offsetTop,
                h:visualViewport.height}})()"""
            )
            if not later:
                viewport = None
                break
            viewport = later
            if baseline["h"] - later["h"] > 80:
                break
    state = await chat("""if(!box||document.activeElement!==box)return null;
        const send=[...document.querySelectorAll('button')].filter(e=>e.offsetWidth&&
        ( /^(发送(?:消息)?|send(?: message)?)$/i.test((e.getAttribute('aria-label')||e.title||e.innerText).trim())||
           (e.closest('.chat-controls')&&e.querySelector('svg.lucide-send'))));
        if(send.length!==1)return null;
        const nodes=[box,send[0]],rects=nodes.map(e=>e.getBoundingClientRect());
        const hit=nodes.map((e,i)=>{const r=rects[i];return e.contains(document.elementFromPoint(
          r.left+r.width/2,r.top+r.height/2))||e.disabled&&getComputedStyle(e).pointerEvents==='none'});
        return [Math.min(...rects.map(r=>r.top)),Math.max(...rects.map(r=>r.bottom)),hit.every(Boolean)]""")
    visible = None
    if state and viewport and baseline["h"] - viewport["h"] > 80:
        visible = bool(state[2]) and 0 <= state[0] + viewport["offset"] < state[1] + viewport["offset"] <= viewport["h"]
    bounds = state[:2] if state else None
    focused = await chat("return !!box&&document.activeElement===box") is True
    compose = getattr(evaluate, "test_composition", None)
    candidate = None
    if compose and state:
        import secrets

        candidate = await compose(chat, "QA" + secrets.token_hex(5))
    await chat("if(box&&document.activeElement===box&&!box.value)box.blur();return true")
    rotate = getattr(evaluate, "test_rotation", None)
    landscape = await rotate(chat) if rotate else None
    cycle = getattr(evaluate, "background_cycle", None)
    recovered = None
    if cycle and await chat("return !!box&&!box.value&&!!hand"):
        hidden = await cycle(evaluate)
        if hidden:
            await asyncio.sleep(0.8)
            state = await chat("return box?[!!hand,!box.value,rows.length]:null")
            if state:
                recovered = state == [True, True, point["n"]]
    lab.record(
        "NEXT-05",
        client=client,
        details={
            **details,
            "field_focused": focused,
            "native_candidate_verified": False,
            "viewport_reduced": bool(viewport and baseline["h"] - viewport["h"] > 80),
            "before_height": baseline["h"],
            "after_height": viewport and viewport["h"],
            "tab_restored": recovered,
            "bounds": bounds,
            "composition": candidate,
            "rotated_layout": landscape,
            "offset": viewport and viewport["offset"],
        },
        候选不误发=False if candidate and candidate.get("unsent") is False else None,
        软键盘无遮挡=visible,
        横竖可用=landscape,
        后台恢复=recovered,
        reason="采集浏览器输入法组合事件、屏幕方向与页签恢复。系统候选选词和应用切后台另核",
    )


async def idle_probe(lab, client, evaluate, frame, proof):
    """Inspect an idle foreground chat without signing in, opening a ticket or sending text."""
    if proof.get("real_device") is not True or proof.get("client_kind") != client or not lab.scope.get("resume"):
        lab.missing("NEXT-05", "实机或访客沿用未确认", "BLOCKED_RESOURCE", client)
        return

    async def chat(script):
        from app.core.target_env import care_portal_url

        origin = care_portal_url()
        return await frame(
            f"""(()=>{{
            if(document.visibilityState!=='visible'||location.origin!=={origin!r}||
                !location.pathname.startsWith('/support/'))return null;
            const box=document.querySelector("textarea:not(:disabled)");
            const hand=[...document.querySelectorAll("button")].find(e=>e.offsetWidth&&!e.disabled&&
              /^(talk to an agent|contact human support|人工客服|联系人工客服)$/i.test(e.innerText.trim()));
            const rows=[...document.querySelectorAll('article')].map(e=>e.innerText);"""
            + script
            + "})()"
        )

    if not await chat(
        "return !!box&&!box.value&&!!hand&&!/等待接入|排队中|waiting for|"
        "agent has joined/i.test(document.body.innerText)"
    ):
        lab.missing("NEXT-05", "未确认空闲输入框，不切换页面", "BLOCKED_RESOURCE", client)
        return
    await keyboard(
        lab, client, {"model": proof.get("device_model"), "real_device": True, "idle_only": True}, evaluate, chat
    )
