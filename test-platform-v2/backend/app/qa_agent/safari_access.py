"""Activate only the visible Test5 entry via the paired iPhone's accessibility inspector."""

import asyncio
import re
from contextlib import suppress

from app.core.target_env import care_entry_url, care_support_prefix

_ENTRY = care_entry_url()
_SUPPORT = care_support_prefix()

READY = f"""(()=> {{
  if (location.href!=={_ENTRY!r}||
      document.visibilityState!=='visible'||window!==top||document.querySelector('iframe'))return false;
  const matches=[...document.querySelectorAll("button")].filter(b=>!b.disabled&&b.offsetWidth&&
        /^(online support|在线客服)$/i.test(b.innerText.trim()));
  if(matches.length!==1)return false;
  const b=matches[0],r=b.getBoundingClientRect();
  return b.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
}})()"""


FRAME = f"""(()=> {{
  if (location.href!=={_ENTRY!r}||
      document.visibilityState!=='visible'||window!==top)return false;
  const frames=document.querySelectorAll('iframe');
  if(frames.length!==1)return false;
  const f=frames[0];
  return f.src.startsWith({_SUPPORT!r})&&
    f.offsetWidth>0&&f.offsetHeight>0&&getComputedStyle(f).visibility==='visible';
}})()"""


async def native_entry(lockdown, evaluate, obs, *, mcp_tap=None):
    """Bind a native activation to the actual foreground document and button."""
    import secrets

    if await evaluate(READY) is not True:
        return False
    key = "__qaTap" + secrets.token_hex(8)
    armed = await evaluate(
        r"""(k=>{
        const b=[...document.querySelectorAll('button')].filter(e=>e.offsetWidth&&!e.disabled&&
           /^(online support|在线客服)$/i.test(e.innerText.trim()));
        if(b.length!==1||window[k])return false;
        const state={trusted:false,label:b[0].innerText.trim()};
        const onClick=e=>{if(e.isTrusted&&e.composedPath().includes(b[0]))state.trusted=true};
        addEventListener('click',onClick,true);
        state.stop=()=>{removeEventListener('click',onClick,true);delete window[k];return state.trusted};
        window[k]=state;return true;
    })('"""
        + key
        + "')"
    )
    if armed is not True:
        return False
    trusted = False
    try:
        if mcp_tap is None:
            opened = await press_support(lockdown, evaluate, obs)
        else:
            label = await evaluate("window." + key + "?.label")

            async def recheck():
                return await evaluate(READY) is True

            opened = False
            if label in ("Online support", "在线客服") and await mcp_tap(label, recheck):
                for _ in range(12):
                    await asyncio.sleep(0.35)
                    if await evaluate(FRAME) is True:
                        opened = True
                        break
    finally:
        with suppress(Exception):
            trusted = await evaluate("window." + key + "?.stop()") is True
        obs.setdefault("automation_diagnostic", {})["trusted_entry_click"] = trusted
    return opened and trusted


async def activate(audit, evaluate, diagnostic):
    if await evaluate(READY) is not True:
        return False
    try:
        async for item in audit.iter_elements():
            diagnostic["visited"] = diagnostic.get("visited", 0) + 1
            if diagnostic["visited"] > 72:
                break
            label = (item.caption or item.spoken_description or "").strip()
            if not re.fullmatch(r"(?:online support|在线客服)(?:[,，、\s]+(?:button|按钮))?", label, re.I):
                continue
            if not item.element or not item.element.identifier or await evaluate(READY) is not True:
                return False
            diagnostic["pressed"] = True
            await audit.perform_press(item.element.identifier)
            for _ in range(8):
                await asyncio.sleep(0.35)
                if await evaluate(FRAME) is True:
                    diagnostic["frame_seen"] = True
                    return True
            return False
        return False
    finally:
        with suppress(Exception):
            await asyncio.wait_for(audit.set_app_monitoring_enabled(False), 1.5)


def press_arguments(args):
    """Normalize the legacy perform_press envelope to the AXAuditElement_v1 schema."""
    if len(args) != 3 or not isinstance(args[0], dict):
        return args
    element = args[0]
    if element.get("ObjectType") != "AXAuditElement_v1" or not isinstance(element.get("Value"), dict):
        return args
    wrapper = element["Value"]
    fields = wrapper.get("Value")
    key = "PlatformElementValue_v1"
    if (
        wrapper.get("ObjectType") != "passthrough"
        or not isinstance(fields, dict)
        or fields.keys() != {key, "Value"}
        or fields[key] != {"ObjectType": "passthrough"}
        or not isinstance(fields["Value"], bytes)
        or not fields["Value"]
    ):
        return args
    value = {key: {"ObjectType": "passthrough", "Value": fields["Value"]}}
    return ({**element, "Value": {**wrapper, "Value": value}}, *args[1:])


async def press_support(lockdown, evaluate, obs):
    state = {}
    obs.setdefault("automation_diagnostic", {})["accessibility"] = state
    try:
        from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit

        class SafariAudit(AccessibilityAudit):
            async def _invoke(self, selector, *args, **kwargs):
                if selector == "deviceElement:performAction:withValue:":
                    normalized = press_arguments(args)
                    state["element_normalized"] = normalized is not args
                    args = normalized
                return await super()._invoke(selector, *args, **kwargs)

        async with asyncio.timeout(18), SafariAudit(lockdown) as audit:
            return await activate(audit, evaluate, state)
    except Exception as exc:
        state["error"] = type(exc).__name__
        return False
