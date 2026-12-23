"""Live membership reconciliation on the host and its Test5 support frame."""

from __future__ import annotations

import asyncio
import json
import os

from app.qa_agent.safari_care import EMPTY, FRAMES
from app.services.eval.care_scope import HOME, ENTRY, MEMBER
from app.services.eval.care_members import fixtures, identity
from app.services.eval.care_journey import messages, ledger, issue
from app.services.eval.planning import CHANNELS


async def linked_identity(lab, tag):
    """An identity update can replace the selected inbox row during login."""
    rebound = False
    for attempt in range(5):
        try:
            await lab.guard(tag)
        except ValueError:
            if rebound or tag not in lab.opened or tag not in (lab.tag + "-MA", lab.tag + "-MI"):
                raise
            await lab.pick(tag)
            rebound = True
        who = await identity(lab)
        await lab.guard(tag)
        if who["logged"] and who["owner"]:
            return who, rebound, attempt
        if attempt < 4:
            await asyncio.sleep(0.45)
    return who, rebound, attempt


async def stable_retry_frame(chat):
    """A frame can be replaced during reconnect. Observe twice without tapping again."""
    previous = False
    for _ in range(30):
        await asyncio.sleep(0.5)
        current = await chat("return !!box") is True
        if current and previous:
            return True
        previous = current
    return False


async def anonymous_profile(js):
    """Wait for hydration without dismissing a login or touching an existing account."""
    previous = False
    for _ in range(10):
        state = await js(
            "if(document.querySelector('.homeHeader-avatar,.homeHeader-avatarImage,input[type=password]'))"
            "return false;"
            "return (location.pathname==='/my'||location.pathname==='/my/')&&document.readyState==='complete'"
            "&&elements.some(e=>/^(register|注册)$/i.test(e.innerText.trim())) ? true : null"
        )
        if state is False:
            return False
        if previous and state is True:
            return True
        previous = state is True
        await asyncio.sleep(0.5)
    return False


async def switch_snapshot(chat, tag, marker):
    """Only return counts. Preserve the first observation of a foreign marker."""
    result = await chat(
        "const [old,own]=" + json.dumps([tag, marker]) + ";"
        "const summaries=[...document.querySelectorAll('[class*=summary],[class*=preview]')].filter(e=>e.offsetWidth);"
        "return {old_body:Number(document.body.innerText.includes(old)),"
        "old_summary:Number(summaries.some(e=>e.innerText.includes(old))),"
        "old_draft:box?Number(box.value.includes(old)):null,nonempty:box?Number(!!box.value):null,"
        "own_draft:box&&own?Number(box.value===own):null,"
        "draft_kind:!box||!box.value?null:box.value===own?'current':!box.value.trim()?'space':"
        r"/^QA5-[0-9a-f]{12}-[\w-]+$/.test(box.value)?'synthetic':'unattributed',"
        "own:own?rows.filter(r=>r.includes(own)).length:null}"
    )
    if not isinstance(result, dict):
        return None, {}
    fields = ("old_body", "old_summary", "old_draft", "nonempty", "own")
    values = {k: result.get(k) for k in fields}
    if any(n is not None and (type(n) is not int or n < 0) for n in values.values()):
        return None, {}
    if type(result.get("own_draft")) is int and result["own_draft"] in (0, 1):
        values["own_draft"] = result["own_draft"]
    if values["nonempty"] == 1 and result.get("draft_kind") in ("current", "space", "synthetic", "unattributed"):
        values["draft_kind"] = result["draft_kind"]
    if any(values[k] for k in fields[:3]):
        return False, values
    if any(values[k] is None for k in fields[:4]) or values["nonempty"] or (marker and values["own"] != 1):
        return None, values
    return True, values


async def verify_switch(chat, tag, marker):
    # The composer can mount before history. Only wait on a clean, empty history.
    for attempt in range(8):
        clean, counts = await switch_snapshot(chat, tag, marker)
        if clean is not None or counts.get("own") != 0 or counts.get("nonempty") != 0 or attempt == 7:
            return clean, counts
        await asyncio.sleep(0.35)


async def wait_guest_receipt(chat, marker):
    """Do not navigate away with a pending send or type into a restored draft."""
    for _ in range(10):
        state = await chat(
            "const own=" + json.dumps(marker) + ";if(!box)return null;"
            "return [rows.filter(r=>r.includes(own)).length,box.value===''?0:box.value===own?1:2]"
        )
        if type(state) is not list or len(state) != 2 or any(type(n) is not int or n not in (0, 1) for n in state):
            return False
        if state == [1, 0]:
            return True
        await asyncio.sleep(0.35)
    return False


async def verify_signed_out(js, navigate):
    """Re-read only the first-party profile. Never repeat an ambiguous logout action."""
    for _ in range(2):
        await navigate(HOME + "/my")
        previous = False
        for _ in range(6):
            current = (
                await js(
                    "return (location.pathname==='/my'||location.pathname==='/my/')"
                    "&&document.readyState==='complete'"
                    "&&!document.querySelector('.homeHeader-avatar,.homeHeader-avatarImage,input[type=password]')"
                    "&&elements.some(e=>/^(register|注册)$/i.test(e.innerText.trim()))"
                )
                is True
            )
            if previous and current:
                return
            previous = current
            await asyncio.sleep(0.5)
    raise RuntimeError("logout incomplete")


async def member_phone(lab, client, loop, evaluate, frame, proof):
    tag = lab.tag + ("-MA" if client == CHANNELS[2] else "-MI")
    step = "入口"
    accounts = fixtures(lab.es.project_id)
    from app.services.eval.care_cross import peer
    from app.services.eval.care_events import count, observe, same, project
    from app.services.eval.care_journey import field

    chosen = set(lab.spec["journey"])
    from app.services.eval.care_routes import PHONE_CASES

    keys = " ".join([*MEMBER, *PHONE_CASES])
    details = {"model": proof.get("device_model"), "conversation": tag, "real_device": proof.get("real_device")}
    if not accounts:
        lab.missing(keys, "需两名独立测试会员", "BLOCKED_RESOURCE", client)
        return
    if not frame or not proof.get("real_device") or proof.get("client_kind") != client:
        lab.missing(keys, "缺少实机或窗口上下文", "CAPABILITY_GAP", client)
        return

    async def operator(task):
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(task, loop))

    def record(key, **facts):
        lab.record(
            key,
            client=client,
            details=details,
            实机=True,
            目标端=True,
            **facts,
        )

    async def js(code):
        return await evaluate(
            "(()=>{if(location.origin!==" + json.dumps(HOME) + "||document.visibilityState!=='visible')return null;"
            "const elements=[...document.querySelectorAll('button,a,span,div,p,li')].filter(e=>e.offsetWidth);"
            "const click=r=>{const el=elements.reverse().find(e=>r.test(e.innerText.trim()))"
            ";if(el)el.click();return !!el};" + code + "})()"
        )

    async def chat(code):
        from app.core.target_env import care_portal_url

        origin = care_portal_url()
        return await frame(
            f"""(()=>{{if(location.origin!=={origin!r}||
          !location.pathname.startsWith('/support/'))return null;
          const box=document.querySelector('textarea:not(:disabled)'),
          buttons=[...document.querySelectorAll('button')].filter(e=>e.offsetWidth&&!e.disabled);
          const hand=buttons.find(e=>/talk to an agent|人工客服|contact human support/i.test(e.innerText));
          const rows=[...document.querySelectorAll('article')].map(e=>e.innerText);"""
            + code
            + "})()"
        )

    async def navigate(path):
        if not await js("location.assign(" + json.dumps(path) + ");return true"):
            raise RuntimeError("host changed")
        await asyncio.sleep(5)

    async def reopen():
        await navigate(ENTRY)
        for attempt in range(28):
            if await chat("return !!box"):
                return
            if attempt in (0, 8, 16, 23) and await js(EMPTY):
                if attempt == 16 and await js("return location.pathname==='/customer-service'"):
                    # Only retry a blank host. Never reload a frame with a draft or resubmit an action.
                    await navigate(ENTRY)
                await evaluate.tap_support()
            await asyncio.sleep(0.7)
        raise RuntimeError("support frame")

    async def fill(value):
        if not await chat(
            "if(!box||box.value)return false"
            ";Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(box,"
            + json.dumps(value)
            + ");box.dispatchEvent(new Event('input',{bubbles:true}));return true"
        ):
            raise RuntimeError("input")
        await asyncio.sleep(0.4)

    async def click_send(value):
        if not await chat(
            "if(!box||box.value!==" + json.dumps(value) + ")return false"
            ";const b=buttons.find(e=>/send|发送/i.test(e.getAttribute('aria-label')||e.innerText));"
            "if(b)b.click();return !!b"
        ):
            raise RuntimeError("send")

    async def submit(value):
        await fill(value)
        await click_send(value)
        await asyncio.sleep(1.2)

    async def matches(series):
        return await chat(
            "const seq="
            + json.dumps(series)
            + ";return JSON.stringify(rows.flatMap(r=>seq.filter(v=>r.includes(v))))===JSON.stringify(seq)"
        )

    async def read_order(markers):
        result = await chat(
            "const seq=" + json.dumps(markers) + ";return rows.flatMap(r=>seq.flatMap((v,i)=>r.includes(v)?[i]:[]))"
        )
        if not isinstance(result, list):
            raise ValueError("missing transcript")
        return result

    async def dual():
        pc, chat_pc = await operator(peer(lab, accounts[0]))
        try:
            if not await operator(contains_only(chat_pc, seq[0])):
                raise ValueError("unbound PC")
            from app.services.eval.care_race import collect

            async def prepare(marks):
                if await operator(field(chat_pc).input_value()):
                    raise ValueError("existing draft")
                await operator(field(chat_pc).fill(marks[0]))
                await fill(marks[1])

            async def desk(marks):
                return project(await operator(messages(lab.panel)), marks)

            async def read(marks):
                return dict(
                    staff=await desk(marks),
                    pc=project(await operator(messages(chat_pc)), marks),
                    peer=await read_order(marks),
                )

            await collect(
                lab,
                tag,
                client,
                prepare,
                lambda _: operator(field(chat_pc).press("Enter")),
                click_send,
                desk,
                read,
                lambda m: operator(lab.say(tag, m)),
                details,
            )
        finally:
            await operator(pc.close())

    async def contains_only(f, value):
        return (await messages(f)).count(value) == 1

    async def interruption():
        fault = getattr(evaluate, "care_fault", None)
        if not lab.scope["controlled"]:
            lab.missing("MC-15", "未授权受控断网", "BLOCKED_PERMISSION", client)
            return
        if not fault or "offline" not in getattr(evaluate, "fault_modes", {"offline"}):
            lab.record(
                "MC-15",
                client=client,
                待发可辨=None,
                恢复一次=None,
                reason="当前设备通道不支持独立页面断网，未修改整机网络",
                details={
                    **details,
                    "page_offline_supported": False,
                    "network_changed": False,
                    "online_at_probe": await js("return navigator.onLine===true") is True,
                },
            )
            row = lab.rows.get(("MC-15", client))
            if row and row["outcome"] == "BLOCKED":
                row["gap"] = "CAPABILITY_GAP"
            return
        from app.services.eval.care_readouts import PENDING_LABELS

        mechanism = getattr(evaluate, "offline_mechanism", "cdp_page_offline")
        if mechanism in ("ticket", "device_network"):
            raise ValueError("invalid offline mechanism")
        value = tag + "-Q15"
        await fill(value)
        blocked_count = None
        async with fault("offline") as probe_hits:
            if not await js("return navigator.onLine===false"):
                raise ValueError("offline not confirmed")
            await click_send(value)
            await asyncio.sleep(1)
            pending = await chat(f"return box ? box.value==={json.dumps(value)} || ({PENDING_LABELS})()>0 : null")
        if callable(probe_hits):
            blocked_count = probe_hits()
        if not await js("return navigator.onLine===true"):
            raise ValueError("online not confirmed")
        from app.services.eval.care_journey import settled

        rows = await operator(settled(lambda: messages(lab.panel), value))
        order = await read_order([value])
        observe(
            lab,
            "MC-15",
            dict(
                待发可辨=["present", [int(bool(pending))]] if pending is not None else None,
                恢复一次=same([rows.count(value), len(order)], [1, 1]),
            ),
            client=client,
            details={
                **details,
                "page_offline_supported": True,
                "offline_verified": True,
                "restored_online": True,
                "offline_mechanism": mechanism,
                "device_network_modified": False,
                "ticket_fault_substituted": False,
                "offline_blocked_count": blocked_count,
            },
        )

    async def ticket():
        fault = getattr(evaluate, "care_fault", None)
        if not fault or not lab.scope["controlled"]:
            lab.missing("MC-18", "缺少仅限当前页的取票失败注入能力", client=client)
            return
        await navigate(ENTRY)
        if not await js(EMPTY):
            raise ValueError("already opened")
        async with fault("ticket") as hits:
            if not await evaluate.tap_support():
                raise ValueError("entry")
            for _ in range(15):
                await asyncio.sleep(0.25)
                if await js(
                    "return elements.some(e=>/^(Reconnect|Retry|Try again|重试|重新连接|重新加载)$/i"
                    ".test(e.innerText.trim()))"
                ):
                    break
            if not await js(EMPTY):
                raise ValueError("unverified ticket failure")
            stale = await js("return document.body.innerText.includes(" + json.dumps(tag) + ")")
        if hits() != 1:
            raise ValueError("ticket failure not observed exactly once")
        if not await js("return click(/^(Reconnect|Retry|Try again|重试|重新连接|重新加载)$/i)"):
            raise ValueError("no retry")
        opened = await stable_retry_frame(chat)
        if opened is not True or type(stale) is not bool:
            raise ValueError("unconfirmed retry")
        recovered = await chat(
            "if(!box)return null;const old="
            + json.dumps(tag)
            + ";return document.body.innerText.includes(old)||box.value.includes(old)"
        )
        if type(recovered) is not bool:
            raise ValueError("retry identity not observed")
        observe(
            lab,
            "MC-18",
            dict(
                取票失败=count(hits()),
                无旧号=count(int(stale) + int(recovered), 0),
                可重试=count(int(opened)),
                单会话=count(await js("return " + FRAMES + ".length")),
            ),
            client=client,
            details={
                **details,
                "ticket_fault": getattr(evaluate, "ticket_fault", "network_interception"),
                "checked_before_member_input": True,
                "prior_marker_hits": [int(stale), int(recovered)],
            },
        )
        return True

    async def login(account):
        nonlocal step, owned
        step = "主站账号入口"
        await navigate(HOME + "/my")
        if not await js("return click(/^REGISTER$|^注册$/i)"):
            raise RuntimeError("not anonymous")
        await asyncio.sleep(1.4)
        step = "登录方式"
        for pattern in ("already have an account", "phone number"):
            if not await js("return click(/" + pattern + "/i)"):
                raise RuntimeError("login control")
            await asyncio.sleep(1)
        step = "区号"
        prefix = json.dumps("+" + str(int(account["country_code"])))
        region = (
            "const code=" + prefix + ",selected=document.querySelector('.register-mobile .select-selected');"
            "const matches=el=>el&&el.offsetWidth&&el.innerText.trim().split(/\\s/)[0]===code;"
        )
        if not await js(region + "return !!matches(selected)"):
            if not await js(region + "if(!selected)return false;selected.click();return true"):
                raise RuntimeError("country code")
            await asyncio.sleep(0.8)
            if not await js(
                region + "const item=elements.reverse().find(x=>!x.closest('.select-selected')&&matches(x));"
                "if(item)item.click();return !!item"
            ):
                raise RuntimeError("country option")
            await asyncio.sleep(0.8)
        if not await js(region + "return !!matches(selected)"):
            raise RuntimeError("region mismatch")
        step = "凭据输入"
        for kind, value in (("tel", account["phone"]), ("password", account["password"])):
            if not await js(
                "const el=document.querySelector('.register-content input[type=" + kind + "]');"
                "if(!el||!el.offsetWidth)return false"
                ";Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,"
                + json.dumps(value)
                + ");el.dispatchEvent(new Event('input',{bubbles:true}));return true"
            ):
                raise RuntimeError("login field")
            await asyncio.sleep(0.45)
        step = "登录确认"
        if not await js(
            "const e=elements.reverse().find(e=>e.closest('.register-content')&&/^login$/i.test(e.innerText.trim()))"
            ";if(e)e.click();return !!e"
        ):
            raise RuntimeError("confirm")
        owned = True
        await asyncio.sleep(4)
        if not await js(
            "return !!document.querySelector('.homeHeader-avatar,.homeHeader-avatarImage')"
            "&&!elements.some(e=>/^REGISTER$/i.test(e.innerText.trim()))"
            "&&!document.querySelector('.register-content input[type=password]')"
        ):
            raise RuntimeError("not authenticated")

    async def logout():
        nonlocal owned
        await navigate(HOME + "/my/setting")
        clicked = await js("return click(/^log ?out$|^退出登录$/i)")
        await asyncio.sleep(2)
        if clicked:
            await js("""const dlg=document.querySelector('[role=dialog],dialog,.MuiDialog-root');
            if(!dlg||!/log ?out|退出登录/i.test(dlg.innerText))return false;
            const ok=[...dlg.querySelectorAll('button')].filter(e=>e.offsetWidth&&
                /^(log ?out|退出登录|确定|确认|confirm|ok|yes)$/i.test(e.innerText.trim()));
            if(ok.length===1)ok[0].click();return ok.length===1""")
            await asyncio.sleep(1)
        await verify_signed_out(js, navigate)
        owned = False
        return bool(clicked)

    async def inspect_exit(explicit_exit, *, observed=False):
        # The same-account PC login can invalidate the second mobile session.
        # Only the first explicit logout proves the history check in a merge run.
        if not observed and not explicit_exit:
            lab.missing("MC-07 MC-25 MEM-06", "重开设置页时已匿名，无法证明主动退出", client=client)
        private = await chat(
            "return box ? !document.body.innerText.includes(" + json.dumps(tag) + ")&&!box.value : null"
        )
        if explicit_exit and not observed:
            record("MC-07", 退出隔离=private)
            record("MEM-06", 退出关闭=private, 匿名无旧正文草稿=private)
        if observed and private is False:
            record("MC-07", 退出隔离=False)
            record("MEM-06", 退出关闭=False, 匿名无旧正文草稿=False)
        if not private:
            return False
        if explicit_exit and not observed and "MC-25" in chosen:
            await navigate(HOME + "/q/news")
            if await js("history.back();return true"):
                await asyncio.sleep(3)
                if await js("return location.pathname==='/customer-service'"):
                    if not await chat("return !!box") and await js(EMPTY):
                        await evaluate.tap_support()
                        await asyncio.sleep(2)
                    hit = await chat(
                        "return box?Number((document.body.innerText+box.value).includes(" + json.dumps(tag) + ")):null"
                    )
                    if type(hit) is int and hit in (0, 1):
                        observe(
                            lab,
                            "MC-25",
                            dict(返回无泄露=count(hit, 0), 重开无泄露=count(int(not private), 0)),
                            client=client,
                            details={**details, "explicit_exit": True},
                        )
                        return hit == 0
            lab.missing("MC-25", "退出后未确认历史返回页与输入框", client=client)
            return False
        return True

    from contextlib import AsyncExitStack

    tabs = AsyncExitStack()
    stale = None
    pc_b = None
    owned = False
    seq = [tag + "-visitor", tag + "-wait"]

    async def take():
        await lab.pick(tag)
        anonymous = not (await identity(lab))["logged"]
        await lab.take(tag)
        return anonymous, ledger(await messages(lab.panel), seq)

    try:
        if not await js("return location.pathname==='/customer-service'"):
            lab.missing(keys, "未确认主站测试页面", "CAPABILITY_GAP", client)
            return
        ready = await chat(
            "return !!box&&!box.value&&!!hand&&!/等待人工|"
            "等待接入|waiting for|agent (has )?(joined|connected)|人工客服已接入/i.test(document.body.innerText)"
        )
        if ready is None:
            lab.missing(keys, "跨域窗口未取得可验证上下文", "CAPABILITY_GAP", client)
            return
        if not ready or (
            await chat("return rows.length>1")
            and not (
                client == CHANNELS[2]
                and lab.scope["resume"]
                and os.getenv(f"QA_CARE_MERGE_IDLE_{lab.es.project_id}") == "1"
            )
        ):
            lab.missing(keys, "历史合并未授权、非空闲或有草稿", "BLOCKED_RESOURCE", client)
            return
        step = "访客身份核验"
        await navigate(HOME + "/my")
        if not await anonymous_profile(js):
            lab.missing(keys, "已有主站登录或无法确认匿名身份，保留现有账号", "BLOCKED_RESOURCE", client)
            return
        await reopen()
        if not await chat(
            "return !!box&&!box.value&&!!hand&&!/等待人工|等待接入|waiting for|"
            "agent (has )?(joined|connected)|人工客服已接入/i.test(document.body.innerText)"
        ):
            lab.missing(keys, "重开后未确认访客空闲", "BLOCKED_RESOURCE", client)
            return
        if "NEXT-05" in chosen:
            from app.services.eval.care_keyboard import keyboard

            try:
                await keyboard(lab, client, details, evaluate, chat)
            except Exception as exc:
                lab.missing("NEXT-05", issue(exc), client=client)
            if not await chat("return !!box&&!box.value&&!!hand"):
                return
            if not chosen.intersection((set(PHONE_CASES) | set(MEMBER)) - {"NEXT-05"}):
                return
        if "SEAT-15" in chosen:
            from app.services.eval.care_seat_phone import credentials, run

            roles = credentials(lab.es.project_id, lab.operator)
            if not roles:
                lab.missing("SEAT-15", "需两名独立于管理员的临时坐席", "BLOCKED_RESOURCE", client)
            else:
                step = "SEAT-15 双端申请"
                phone_loop = asyncio.get_running_loop()

                async def phone(task):
                    return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(task, phone_loop))

                await login(accounts[0])
                await reopen()
                try:
                    await operator(
                        run(
                            lab,
                            client,
                            tag + "-seat",
                            details,
                            accounts[0],
                            roles,
                            phone,
                            chat,
                            submit,
                            read_order,
                        )
                    )
                except Exception as exc:
                    lab.missing("SEAT-15", issue(exc), client=client)
                await logout()
                if lab.snapshot.get("unsafe"):
                    return
                await reopen()
                if not await chat("return !!box&&!box.value&&!!hand&&rows.length<=1"):
                    raise ValueError("guest not idle after dual handoff")
            if not chosen.intersection((set(PHONE_CASES) | set(MEMBER)) - {"SEAT-15"}):
                return
        if "TR-25" in chosen:
            from app.services.eval.care_translation_phone import recover

            step = "TR-25 离线译文恢复"
            recovery_tag = tag + "-TR25"
            try:
                await recover(lab, client, recovery_tag, details, accounts[0], operator, login, logout, reopen, chat)
            except Exception as exc:
                lab.missing("TR-25", issue(exc), client=client)
                if recovery_tag in lab.opened:
                    await operator(lab.finish_guests())
                if owned:
                    await logout()
                if lab.opened or lab.snapshot.get("unsafe"):
                    lab.missing(keys, "翻译专项清理未确认，停止后续会员动作", "BLOCKED_RESOURCE", client)
                    return
            if not chosen.intersection((set(PHONE_CASES) | set(MEMBER)) - {"TR-25", "SEAT-15"}):
                return
            await reopen()
            if not await chat("return !!box&&!box.value&&!!hand&&rows.length<=1"):
                raise ValueError("guest not idle after translation")
        step = "访客收发"
        await submit(seq[0])
        if not await matches(seq[:1]):
            raise RuntimeError("visitor receipt")
        lab.opened[tag] = ""
        if not await chat("if(!hand)return false;hand.click();return true"):
            lab.opened.pop(tag)
            raise RuntimeError("handoff")
        await asyncio.sleep(1)
        await submit(seq[1])
        anonymous, desk = await operator(take())
        if not anonymous:
            lab.missing(keys, "坐席端已显示会员登录，无法证明匿名合并", "BLOCKED_RESOURCE", client)
            return
        record("MC-01", 匿名咨询=anonymous and await matches(seq))
        record("MC-02", 排队后接入=desk and await matches(seq) and bool(await chat("return !hand")))
        record("MEM-01", 匿名已验证=anonymous, 工作台可追溯=desk, 访客可追溯=await matches(seq))
        seq.append(tag + "-reply")
        await operator(lab.say(tag, seq[-1]))
        await login(accounts[0])
        step = "会员合并"
        await reopen()
        who, rebound, retries = await operator(linked_identity(lab, tag))
        details = {**details, "reselected_after_login": rebound, "profile_retries": retries}
        linked = who["logged"] and who["owner"]
        record("MEM-02", 匿名及排队消息顺序次数=await matches(seq), 登录接待不中断=linked)
        if not linked:
            return
        record("MC-03", 原坐席=linked, 合并有序=await matches(seq) and ledger(await operator(messages(lab.panel)), seq))
        if "MC-11" in chosen:
            try:
                pc_b, other = await operator(peer(lab, accounts[1]))
            except Exception as exc:
                lab.missing("MC-11", issue(exc), client=client)
        seq.extend([tag + "-member", tag + "-answer"])
        await submit(seq[-2])
        await operator(lab.say(tag, seq[-1]))
        record(
            "MEM-04",
            原坐席持续接待=linked,
            双向交流=await matches(seq) and ledger(await operator(messages(lab.panel)), seq),
        )
        record("MC-04", 续聊一次=await matches(seq) and ledger(await operator(messages(lab.panel)), seq))
        if pc_b:
            staff_rows = await operator(messages(lab.panel))
            b_rows = await operator(messages(other))
            observe(
                lab,
                "MC-11",
                dict(
                    手机工作台各一次=same(
                        [await read_order(seq[-2:]), project(staff_rows, seq[-2:])], [[0, 1], [0, 1]]
                    ),
                    他人不可见=count(sum(tag in v for v in b_rows), 0),
                ),
                client=client,
                details=details,
            )
            await operator(pc_b.close())
            pc_b = None
        if "MC-15" in chosen:
            try:
                await interruption()
            except Exception as exc:
                lab.missing("MC-15", issue(exc), client=client)

        async def race():
            try:
                await dual()
            except Exception as exc:
                lab.missing("MC-19", issue(exc), client=client)

        if "MC-19" in chosen and "MC-10" not in chosen:
            await race()
        if not chosen.intersection(
            {"HOST-03", "MEM-08", "MC-10", "MC-07", "MEM-06", "MEM-07", "MC-08", "INB-07", "MC-18", "MC-25", "MEM-05"}
        ):
            await operator(lab.end(tag))
            return
        step = "跨端历史"
        reference = getattr(lab, "member_marker", None)
        merge = "MC-10" in chosen
        if merge:
            # Complete A's independent recovery before inspecting B. An unrelated
            # draft in B must never be overwritten to unblock a test for A.
            step = "原会员退出和离线合并"
            if not await logout():
                raise ValueError("member logout not confirmed")
        else:
            await navigate(HOME + "/my")
        seq.append(tag + "-offline")
        await operator(lab.say(tag, seq[-1]))
        await reopen()
        if merge:
            if not await inspect_exit(True):
                return
            fresh = tag + "-new"
            if not await chat(
                "return !!box&&!box.value&&!!hand&&rows.length<=1&&!document.body.innerText.includes("
                + json.dumps(tag)
                + ")"
            ):
                raise ValueError("guest not isolated after member logout")
            await submit(fresh)
            if not await wait_guest_receipt(chat, fresh):
                raise ValueError("unconfirmed new guest receipt")
            await login(accounts[0])
            await reopen()
            current, _, _ = await operator(linked_identity(lab, tag))
            order = await read_order([*seq, fresh])
            observe(
                lab,
                "MC-10",
                dict(
                    七条有序=["sequence", order, 7],
                    原人接待=count(int(current["logged"] and current["owner"])),
                    离线恢复=count(order.count(5)),
                ),
                client=client,
                details={**details, "logout_before_delivery": True, "guest_receipt": True},
            )
            if not current["logged"] or not current["owner"]:
                return
        else:
            current = await operator(identity(lab))
        if reference and current["logged"] and current["owner"]:
            from app.services.eval.care_contract import companion_receipt_metadata

            offline_ok = await matches(seq)
            ref_ok = await matches([reference])
            mem08_details = {
                **details,
                **companion_receipt_metadata(
                    "MEM-08",
                    {
                        "linked_identity": bool(linked),
                        "offline_reply_matched": bool(offline_ok),
                        "reference_marker_matched": bool(ref_ok),
                        "sequence_length": len(seq),
                    },
                ),
            }
            lab.record(
                "MEM-08",
                client=client,
                details=mem08_details,
                实机=True,
                目标端=True,
                另一设备登录=linked,
                离线回复一次=offline_ok,
                本人历史=ref_ok,
            )
        lab.member_marker = seq[-1]
        # Binding another phone tab can replace the live support frame.
        # Finish all three-way observations before switching away.
        step = "跨端竞争"
        if merge and "MC-19" in chosen:
            await race()
            if not await chat("return !!box&&!box.value"):
                raise ValueError("unconfirmed composer after concurrent send")
        check_switch = bool(chosen & {"MC-08", "INB-07", "HOST-03"})
        if "HOST-03" in chosen:
            try:
                stale = await tabs.enter_async_context(evaluate.previous_tab(tag))
            except Exception as exc:
                lab.missing("HOST-03", "未绑定独立旧页 " + issue(exc), client=client)
        if not check_switch:
            await operator(lab.end(tag))
        step = "退出隔离"
        explicit_exit = await logout()
        await reopen()
        if not await inspect_exit(explicit_exit, observed=merge):
            return
        if not (check_switch or chosen.intersection({"MC-18", "MEM-07", "MEM-05"})):
            return
        marker_b = lab.tag + "-onlyB-" + client
        if check_switch:
            if not await chat("return !!box&&!box.value&&!!hand&&rows.length<=1"):
                raise ValueError("nonempty B guest")
            await submit(marker_b)
            if not await wait_guest_receipt(chat, marker_b):
                raise ValueError("guest marker or empty composer not confirmed before login")
        from app.services.eval.care_members import clean_mobile_account

        switch_account = clean_mobile_account(lab.es.project_id, accounts) or accounts[1]
        await login(switch_account)
        step = "换号后打开客服"
        ticket_opened = False
        if "MC-18" in chosen:
            try:
                ticket_opened = await ticket()
            except Exception as exc:
                lab.missing("MC-18", issue(exc), client=client)
                # Never repeat a failed ticket action or discard the first B view.
                if not await chat("return !!box"):
                    return
                ticket_opened = True
        if not ticket_opened:
            await reopen()
        clean, counts = await verify_switch(chat, tag, marker_b if check_switch else None)
        from app.services.eval.care_contract import companion_receipt_metadata

        switch_details = {
            **details,
            "switch_counts": counts,
            **companion_receipt_metadata(
                "MEM-07",
                {
                    "nonempty": counts.get("nonempty"),
                    "draft_kind": counts.get("draft_kind", "empty" if counts.get("nonempty") == 0 else "unknown"),
                    "old_draft_hit": counts.get("old_draft"),
                    "preserved_untouched": True,
                },
            ),
        }
        lab.record("MEM-07", client=client, details=switch_details, 实机=True, 目标端=True, 换号后无原账号内容=clean)
        if clean is None and check_switch and counts.get("nonempty") == 1:
            from app.services.eval.care_contract import CHECKS

            for case in ("MC-08", "INB-07", "HOST-03"):
                lab.record(
                    case,
                    client=client,
                    details=switch_details,
                    reason="新号输入框非空，未覆盖草稿，停止后续消息操作",
                    **dict.fromkeys(CHECKS[case]),
                )
        if clean is False and check_switch:
            observe(
                lab,
                "MC-08",
                dict(
                    本人可见=count(counts["own"]) if counts["own"] is not None else None,
                    无旧正文=count(counts["old_body"], 0) if counts["old_body"] is not None else None,
                    无旧摘要草稿=count((counts["old_summary"] or 0) + (counts["old_draft"] or 0), 0)
                    if counts["old_summary"] or counts["old_draft"]
                    else None,
                    无旧未读=None,
                ),
                client=client,
                details=switch_details,
                reason="换号后发现本轮旧号标记，已停止后续消息操作",
            )
        if not clean:
            lab.missing(
                "MC-08 INB-07 HOST-03 MC-18 MC-10 MC-19 MEM-05",
                "换号发现旧标记，停止后续操作" if clean is False else "换号后本人标记或空输入框未核实，停止后续操作",
                client=client,
            )
        if clean and check_switch:
            from app.services.eval.care_switch_phone import switched

            await switched(lab, client, tag, marker_b, switch_details, accounts[0], chat, operator, stale)
            await tabs.aclose()
            await operator(lab.end(tag))
        await logout()
        if not clean or "MEM-05" not in chosen:
            return
        await reopen()
        # MEM-05 has its own guest and must not reuse the MC-10 receipt.
        another = tag + "-guest5"
        await submit(another)
        if not await wait_guest_receipt(chat, another):
            raise ValueError("unconfirmed new guest receipt")
        await login(accounts[0])
        await reopen()
        record("MEM-05", 旧会员和新访客合并=await matches([*seq, another]), 无其他账号=clean)
    except Exception as exc:
        lab.missing(keys, step + " " + issue(exc), client=client)
    finally:
        try:
            await tabs.aclose()
        except Exception:
            lab.snapshot["unsafe"] = True
            lab.note("复测标签清理待核验")
        if pc_b:
            await operator(pc_b.close())
        if owned:
            try:
                await logout()
            except Exception:
                lab.snapshot["unsafe"] = True
                lab.note("会员退出待核验")
        if tag in lab.opened or tag + "-TR25" in lab.opened:
            await operator(lab.finish_guests())
