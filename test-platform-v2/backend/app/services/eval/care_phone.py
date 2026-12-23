"""Real device visit keeps the browser lease until the operator's response is observed."""

from __future__ import annotations
import asyncio
import re
import json
from app.services.eval.care import PORTAL
from app.qa_agent.safari_care import EMPTY, VISIBLE
from app.services.eval.care_scope import ENTRY, MEMBER
from app.services.eval.care_journey import issue, messages
from app.services.eval.mobile_h5 import store_screenshots
from app.services.eval.planning import CHANNELS

from app.services.eval.care_routes import PHONE_CASES

BUTTONS = r"""[...document.querySelectorAll('button')].filter(e=>!e.disabled&&e.getBoundingClientRect().width>0)"""
HAND = r"/^(?:联系)?人工客服$|talk to an agent|live agent|human (agent|support)|contact (customer service|support)/i"
ACTIVE = r"/人工客服已接入|agent (has )?(joined|connected)|connected to (an? )?(agent|human)|live agent connected/i"
WAIT = r"/等待人工|waiting|queue|connecting/i"


def ios_session_blocked(exc):
    return isinstance(exc, RuntimeError) and str(exc).startswith(
        (
            "Safari 项目设备绑定",
            "Safari 原生会话建立结果不确定",
            "未找到可独占的前台 Safari 测试页",
            "目标 Safari 标签页未在前台",
            "目标真机客户端 'ios_real_safari' 当前未连接",
            "远程 iOS Safari WebDriver 未返回有效 sessionId",
        )
    )


def native_entry_confirmed(obs):
    method = obs.get("input_method")
    if method == "iphone_mcp" and obs.get("automation") == "inspector":
        diag = obs.get("automation_diagnostic", {})
        return diag.get("iphone_mcp") == "ready" and diag.get("trusted_entry_click") is True
    if method in ("webdriver_element_click", "webkit_touch", "iphone_mcp"):
        return (
            obs.get("automation") == "isolated"
            and obs.get("automation_diagnostic", {}).get("trusted_entry_click") is True
        )
    return (
        method == "ios_accessibility_press" and obs.get("automation_diagnostic", {}).get("trusted_entry_click") is True
    )


async def mobile(lab, client):
    from app.qa_agent.mobile_devices import visit_browser_on_client
    from app.qa_agent.mobile_page import care_observer
    from app.qa_agent.safari_remote import project_target, target as safari_target, visit_project

    loop = asyncio.get_running_loop()
    tag = lab.tag + ("-D" if client == CHANNELS[2] else "-I")
    reply = tag + "-response"

    async def staff():
        await lab.pick(tag)
        delivered = (await messages(lab.panel)).count(tag) == 1
        await lab.take(tag)
        await lab.say(tag, reply)
        return delivered

    async def run(target, key):
        facts = {}
        details = {}

        async def observe(obs, evaluate, screenshot):
            async def js(expr):
                code = (
                    "(()=>{if(location.href!=="
                    + json.dumps(target)
                    + "||document.visibilityState!=='visible')return null;const buttons="
                    + BUTTONS
                    + ";const text=document.body.innerText;"
                    + expr
                    + "})()"
                )
                value = await evaluate(code)
                if value is None:
                    raise RuntimeError("target changed")
                return value

            if target == ENTRY:
                await asyncio.sleep(3.5)
                frame = getattr(evaluate, "support_frame", None)
                opened = await js(
                    "if([...document.querySelectorAll('iframe')].some(e=>e.offsetWidth&&e.offsetHeight))return true;"
                    "const b=buttons.find(e=>/online support|在线客服/i.test(e.innerText));"
                    "return !!b"
                )
                if opened and await js(EMPTY):
                    tap = getattr(evaluate, "tap_support", None)
                    opened = bool(tap and await tap())
                details["entry_click"] = opened
                details["automation"] = obs.get("automation")
                if client == CHANNELS[3]:
                    details["automation_diagnostic"] = dict(obs.get("automation_diagnostic", {}))
                    details["input_method"] = obs.get("input_method")
                    if not opened or not native_entry_confirmed(obs):
                        opened = False
                        details["entry_click"] = False
                        details["native_tap_unavailable"] = True
                        facts["主站客服窗口可见"] = None
                        facts["客服来源"] = None
                if opened:
                    for attempt in range(14):
                        await asyncio.sleep(0.75)
                        visible = await js(VISIBLE)
                        verified = False
                        if visible and frame:
                            try:
                                verified = (
                                    await frame(
                                        "!!document.querySelector('textarea')&&document.visibilityState==='visible'"
                                    )
                                    is True
                                )
                            except Exception as exc:
                                details["frame_error"] = type(exc).__name__
                        if visible and verified:
                            break
                        if (
                            attempt == 6
                            and not visible
                            and not verified
                            and not obs.get("care_frame_http")
                            and client != CHANNELS[3]
                        ):
                            tap = getattr(evaluate, "tap_support", None)
                            if tap and await js(EMPTY):
                                await tap()
                    details.update(
                        window_visible=bool(visible),
                        source_confirmed=bool(verified),
                        attempts=attempt + 1,
                        console_categories=obs.get("console_errors", [])[:4],
                    )
                    facts["主站客服窗口可见"] = visible or None
                    facts["客服来源"] = verified or None
                    details["frame_http"] = obs.get("care_frame_http")
                    if not visible and details["automation"] in {"disabled", "unavailable"}:
                        details["native_tap_unavailable"] = True
                    intended = (set(PHONE_CASES) | set(MEMBER)) & set(lab.spec["journey"])
                    if (
                        "NEXT-05" in intended
                        and visible
                        and verified
                        and not lab.staff
                        and lab.scope.get("member_write")
                    ):
                        from app.services.eval.care_keyboard import idle_probe

                        try:
                            await idle_probe(lab, client, evaluate, frame, obs.get("client_evidence", {}))
                        except Exception as exc:
                            lab.missing("NEXT-05", issue(exc), client=client)
                    if intended and visible and verified and lab.staff and lab.scope.get("member_write"):
                        from app.services.eval.care_identity import member_phone

                        await asyncio.sleep(2.2)
                        await member_phone(
                            lab,
                            client,
                            loop,
                            evaluate,
                            getattr(evaluate, "support_frame", None),
                            obs.get("client_evidence", {}),
                        )
                return
            resumed = bool(obs.get("care", {}).get("resumed"))
            if resumed and not lab.scope.get("resume"):
                lab.missing(key, "保留旧访客，需显式允许沿用空闲测试访客复测", "BLOCKED_RESOURCE", client)
                return
            idle = (
                "buttons.some(e=>" + HAND + ".test(e.innerText))&&!" + ACTIVE + ".test(text)&&!" + WAIT + ".test(text)"
            )
            if not await js("const e=document.querySelector('textarea:not(:disabled)');return !!e&&!e.value&&" + idle):
                lab.missing(key, "非空闲、有草稿或未能确认状态，未发消息", "BLOCKED_RESOURCE", client)
                return
            details["resumed"] = resumed
            if not await js(
                """const e=document.querySelector('textarea:not(:disabled)');
              if(!e||e.value||!!localStorage.getItem('care-activated')!=="""
                + json.dumps(resumed)
                + """||!("""
                + idle
                + """))return false;
              Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(e,'"""
                + tag
                + """');
              e.dispatchEvent(new Event('input',{bubbles:true}));return true"""
            ):
                return
            await asyncio.sleep(0.4)
            if not await js(
                r"""const e=document.querySelector('textarea');if(e.value!=='"""
                + tag
                + r"""')return false;
                const send=buttons.find(b=>/发送消息|^send/i.test(
                    b.ariaLabel||b.getAttribute('aria-label')||b.innerText)||
                    b.getAttribute('type')==='submit');
                if(send)send.click();else e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',
                    code:'Enter',bubbles:true,cancelable:true}));return true"""
            ):
                return
            await asyncio.sleep(1.5)
            token = await js(
                "return text.includes('" + tag + "')?(localStorage.getItem('care-activated')||'').slice(0,8):''"
            )
            if not re.fullmatch("[a-zA-Z0-9-]{8}", token):
                raise ValueError("no acknowledgement")
            details.update(conversation=token, messages=[tag, reply])
            lab.opened[tag] = token
            if not await js(
                "const b=buttons.find(e=>" + HAND + ".test(e.innerText));if(!b)return false;b.click();return true"
            ):
                lab.opened.pop(tag)
                raise ValueError("no handoff")
            await asyncio.sleep(1)
            facts["等待推送"] = await js("return " + WAIT + ".test(text)") or None
            facts["手机到工作台"] = await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(staff(), loop))
            await asyncio.sleep(1)
            seen = (
                "return [...document.querySelectorAll('article')].filter(e=>e.innerText.includes('"
                + reply
                + "')).length"
            )
            facts["坐席回复次数"] = (await js(seen), 1)
            facts["人工接入"] = await js("return " + ACTIVE + ".test(text)") or None
            if not resumed:
                details["screenshots"] = store_screenshots(
                    lab.es.project_id, lab.es.id, {"screenshot_png": await screenshot(obs["mobile_checks"])}
                )
                facts["实机画面"] = bool(details["screenshots"]) or None
            else:
                facts["仅核对本轮发言次数"] = (
                    await js(
                        "return [...document.querySelectorAll('article')].filter(e=>e.innerText.includes('"
                        + tag
                        + "')).length"
                    ),
                    2,
                )
            await js("setTimeout(()=>location.reload(),50);return true")
            await asyncio.sleep(3.4)
            samples = []
            for _ in range(10):
                samples.append(await js(seen))
                if samples[-1] or len(samples) >= 10:
                    break
                await asyncio.sleep(0.65)
            details["reload_counts"] = samples
            facts["重载回复次数"] = (samples[-1], 1)
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(lab.end(tag), loop))
            await asyncio.sleep(1)
            facts["恢复人工入口"] = await js("return buttons.some(e=>" + HAND + ".test(e.innerText))")

        observe.entry_only = (  # type: ignore[attr-defined]
            target == ENTRY and not lab.scope.get("member_write") and "NEXT-05" not in lab.spec["journey"]
        )
        token = care_observer.set(observe)
        binding = safari_target.set(None)
        try:
            selected = project_target(lab.es.project_id) if client == CHANNELS[3] and target == ENTRY else None
            if selected:
                safari_target.set(selected)
            observed = await asyncio.to_thread(
                visit_project if selected else visit_browser_on_client,
                target,
                client_target=selected[0] if selected else client,
                owner=f"eval:{lab.es.id}:care",
                timeout_seconds=750 if target == ENTRY and lab.scope.get("member_write") else 75,
            )
            proof = observed.get("client_evidence", {})
            blocked = details.get("native_tap_unavailable")
            reason = "主站入口已触发，窗口或来源缺证" if key == "CARE-HOST" and not all(facts.values()) else ""
            if blocked:
                diagnostic = details.get("automation_diagnostic") or {}
                if diagnostic.get("trusted_entry_click"):
                    reason = "Safari 已收到可信入口点击，未确认对应客服框可见，需复查页面和接入环境"
                elif details.get("automation") == "isolated":
                    reason = "Safari 原生会话未取得与唯一客服入口绑定的可信点击，未执行会员操作"
                elif diagnostic.get("accessibility", {}).get("pressed"):
                    reason = "Safari 未提供远程自动化会话，辅助功能已请求按压但未收到可信入口点击"
                else:
                    reason = "Safari 未提供可验证的原生点击或主站客服窗口，需核对设备后复测"
                lab.missing(" ".join([*MEMBER, *PHONE_CASES]), reason, "BLOCKED_RESOURCE", client)
            if facts:
                lab.record(
                    key,
                    reason=reason,
                    client=client,
                    details={**details, "model": proof.get("device_model")},
                    实机=proof.get("real_device") or None,
                    目标端=proof.get("client_kind") == client,
                    **facts,
                )
                if blocked and (key, client) in lab.rows:
                    lab.rows[key, client]["gap"] = "BLOCKED_RESOURCE"
            else:
                lab.missing(
                    key,
                    reason if blocked else "未识别可操作入口或未获得设备观测",
                    "BLOCKED_RESOURCE" if blocked else "CAPABILITY_GAP",
                    client,
                )
        except Exception as exc:
            if key == "CARE-HOST" and not facts and client == CHANNELS[3] and ios_session_blocked(exc):
                lab.missing(
                    " ".join([*MEMBER, *PHONE_CASES]),
                    "Safari 主站会话未就绪，未进入会员验证 " + issue(exc),
                    "BLOCKED_RESOURCE",
                    client,
                )
            lab.missing(
                key,
                issue(exc),
                "CAPABILITY_GAP" if facts or (key == "CARE-E2E" and tag in lab.opened) else "BLOCKED_RESOURCE",
                client,
            )
        finally:
            safari_target.reset(binding)
            care_observer.reset(token)

    if lab.staff and lab.scope["exchange"]:
        await run(PORTAL, "CARE-E2E")
    if lab.scope["host"] and not lab.opened:
        await run(ENTRY, "CARE-HOST")
        if not lab.staff and lab.scope.get("member_write"):
            lab.missing(
                " ".join([*MEMBER, *PHONE_CASES]), "缺少专属测试坐席，未执行会员写入", "BLOCKED_RESOURCE", client
            )
        else:
            lab.missing(" ".join(MEMBER), "主站跨域客服窗口尚未取得实机会员登录和身份对账证据", client=client)
