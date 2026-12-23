"""Short-lived Android Chrome probes scoped to the idle Test5 support frame."""

import asyncio

from app.qa_agent.care_faults import ENTRY


def attach(evaluate, cdp):
    async def composing(chat, marker):
        if not await evaluate(
            f"location.href==='{ENTRY}'&&document.visibilityState==='visible'&&"
            "document.querySelectorAll('iframe').length===1&&document.activeElement===document.querySelector('iframe')"
        ):
            return None
        if not await chat("""if(!box||box.value||!hand||document.activeElement!==box)return false;
          box.addEventListener('compositionstart',e=>{if(e.isTrusted)box.dataset.qaComposition='1'},{once:true});
          box.addEventListener('compositionend',e=>{if(e.isTrusted)box.dataset.qaCommitted='1'},{once:true});
          return true"""):
            return None
        committed = marker + "测试"
        try:
            cdp("Input.imeSetComposition", {"text": marker, "selectionStart": len(marker), "selectionEnd": len(marker)})
            await asyncio.sleep(0.4)
            sample = await chat(
                """if(!box||document.activeElement!==box||box.dataset.qaComposition!=='1')return null;
                return {unsent:!rows.some(t=>t.includes('"""
                + marker
                + """')),bound:box.value==='"""
                + marker
                + """'}"""
            )
            if not sample or not sample["bound"] or not sample["unsent"]:
                return sample
            # This is a Chromium commit, not a native keyboard Enter selection.
            if not await evaluate(
                f"location.href==='{ENTRY}'&&document.visibilityState==='visible'&&"
                "document.activeElement===document.querySelector('iframe')"
            ) or not await chat("return !!box&&!!hand&&document.activeElement===box&&box.value==='" + marker + "'"):
                return None
            cdp("Input.insertText", {"text": committed})
            await asyncio.sleep(0.4)
            evidence = await chat(
                "if(!box||document.activeElement!==box)return null;return {"
                "committed:box.dataset.qaCommitted==='1'&&box.value==='" + committed + "',"
                "unsent:!rows.some(t=>t.includes('" + marker + "'))}"
            )
            return {**sample, **evidence, "native_selection": False} if evidence else None
        finally:
            if await chat("return !!box&&document.activeElement===box&&box.value==='" + marker + "'"):
                cdp("Input.imeSetComposition", {"text": "", "selectionStart": 0, "selectionEnd": 0})
            if not await chat(
                "if(!box)return false;delete box.dataset.qaComposition;delete box.dataset.qaCommitted;"
                "if(document.activeElement===box&&box.value==='" + committed + "'){"
                "Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(box,'');"
                "box.dispatchEvent(new Event('input',{bubbles:true}))}return !box.value&&!!hand"
            ):
                raise RuntimeError("IME cleanup not confirmed")

    async def rotation(chat):
        allowed = f"location.href==='{ENTRY}'&&document.visibilityState==='visible'"
        if not await evaluate(
            allowed + "&&screen.orientation?.type.startsWith('portrait')&&!document.fullscreenElement"
        ):
            return None
        if not await chat("return !!box&&!box.value&&!!hand"):
            return None
        result = None
        try:
            # Rotate the foreground document. Do not change device settings or emulate screen metrics.
            cdp(
                "Runtime.evaluate",
                {
                    "expression": "(async()=>{if(" + allowed + "){await document.documentElement.requestFullscreen();"
                    "await screen.orientation.lock('landscape')}})()",
                    "awaitPromise": True,
                    "userGesture": True,
                },
            )
            await asyncio.sleep(0.9)
            if await evaluate(allowed + "&&screen.orientation.type.startsWith('landscape')&&innerWidth>innerHeight"):
                result = await chat("""if(!box||!hand)return null;
                    const r=box.getBoundingClientRect();return !box.value&&r.width>0&&r.height>0&&
                      r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight""")
        finally:
            restored = await evaluate(
                """(async()=>{
              if(location.href!=='"""
                + ENTRY
                + """')return false;
              if(document.fullscreenElement===document.documentElement){
                 try{screen.orientation.unlock()}finally{await document.exitFullscreen()}
              }
              return !document.fullscreenElement;
            })()"""
            )
            await asyncio.sleep(0.8)
            if not restored or not await evaluate(allowed + "&&screen.orientation.type.startsWith('portrait')"):
                raise RuntimeError("rotation restore unconfirmed")
        if result is not None and await chat("return !!box&&!box.value&&!!hand&&box.offsetWidth>0"):
            return result
        return None

    evaluate.test_composition = composing
    evaluate.test_rotation = rotation
