"""Optional WebKit/Safari page-scoped fault injection (ticket & offline), never modifying OS network."""

import asyncio
import json
import re
import secrets
from contextlib import asynccontextmanager

from app.core.target_env import care_portal_url
from app.qa_agent.care_faults import ENTRY, TICKET


def attach(evaluate, send, methods, *, allow_offline=False):
    allowed_modes = {"ticket", "offline"} if allow_offline else {"ticket"}

    @asynccontextmanager
    async def fault(kind):
        event = "Network.requestIntercepted"
        if (
            kind not in allowed_modes
            or event in methods
            or not await evaluate("location.href==='" + ENTRY + "'&&document.visibilityState==='visible'")
        ):
            raise ValueError("unbound WebKit interception")
        support_origin = care_portal_url().rstrip("/")
        if kind == "ticket":
            pattern = {
                "url": "^" + re.escape(TICKET) + r"(?:\?.*)?$",
                "stage": "request",
                "isRegex": True,
                "caseSensitive": True,
            }
        else:
            pattern = {
                "url": "^" + re.escape(support_origin) + r"/.*$",
                "stage": "request",
                "isRegex": True,
                "caseSensitive": True,
            }
        hits = []
        tasks = []

        async def handle(params):
            key = params["requestId"]
            req_url = params["request"]["url"]
            should_fail = (
                req_url.partition("?")[0] == TICKET
                if kind == "ticket"
                else req_url.startswith(support_origin + "/")
            )
            if should_fail:
                await send("Network.interceptRequestWithError", requestId=key, errorType="General")
                hits.append(1)
            else:
                await send("Network.interceptContinue", requestId=key, stage="request")

        def intercepted(message):
            tasks.append(asyncio.create_task(handle(message["params"])))

        methods[event] = intercepted
        offline_key = json.dumps("__qaWebkitOffline" + secrets.token_hex(10)) if kind == "offline" else None
        try:
            await send("Network.setInterceptionEnabled", enabled=True)
            try:
                await send("Network.addInterception", **pattern)
                if offline_key:
                    await evaluate(_arm_page_offline_flag(offline_key, ENTRY))
                try:
                    yield lambda: len(hits)
                finally:
                    if offline_key:
                        await evaluate(f"window[{offline_key}]?.()===true")
                    await send("Network.removeInterception", **pattern)
            finally:
                await send("Network.setInterceptionEnabled", enabled=False)
        finally:
            methods.pop(event, None)
            await asyncio.gather(*tasks)

    evaluate.care_fault = fault
    evaluate.fault_modes = set(allowed_modes)
    if allow_offline:
        evaluate.offline_mechanism = "webkit_page_offline"


def _arm_page_offline_flag(key: str, entry: str) -> str:
    return (
        """((key,entry)=>{
        if(window!==top||location.href!==entry||document.visibilityState!=='visible'||window[key])return false;
        const origDesc=Object.getOwnPropertyDescriptor(Navigator.prototype,'onLine')
          ||Object.getOwnPropertyDescriptor(navigator,'onLine');
        try{
            Object.defineProperty(navigator,'onLine',{configurable:true,get:()=>false});
        }catch(_e){return false;}
        window.dispatchEvent(new Event('offline'));
        window[key]=()=>{
            if(origDesc&&origDesc.configurable!==false){
                try{delete navigator.onLine;}catch(_e){}
            }else{
                try{Object.defineProperty(navigator,'onLine',{configurable:true,get:()=>true});}catch(_e){}
            }
            delete window[key];
            window.dispatchEvent(new Event('online'));
            return navigator.onLine===true&&location.href===entry;
        };
        return navigator.onLine===false;
    })("""
        + f"{key},{json.dumps(entry)})"
    )


def _arm_frame_offline_script(key: str, support_origin: str) -> str:
    return (
        """((key,origin)=>{
        if(location.origin!==origin||!location.pathname.startsWith('/support/')||window[key])return false;
        const origFetch=window.fetch;
        const origWsSend=window.WebSocket?window.WebSocket.prototype.send:null;
        const origDesc=Object.getOwnPropertyDescriptor(Navigator.prototype,'onLine')
          ||Object.getOwnPropertyDescriptor(navigator,'onLine');
        let blockedFetch=0, blockedWs=0;
        function offlineFetch(input, options){
            const url=new URL(input instanceof Request?input.url:input,document.baseURI);
            if(url.origin===origin){
                blockedFetch++;
                return Promise.reject(new TypeError('Failed to fetch (page offline)'));
            }
            return origFetch.apply(this,arguments);
        }
        function offlineWsSend(){
            blockedWs++;
            throw new DOMException('WebSocket offline (page-scoped)','InvalidStateError');
        }
        try{
            Object.defineProperty(navigator,'onLine',{configurable:true,get:()=>false});
        }catch(_e){return false;}
        window.fetch=offlineFetch;
        if(origWsSend)window.WebSocket.prototype.send=offlineWsSend;
        window.dispatchEvent(new Event('offline'));
        window[key]=()=>{
            const ok=window.fetch===offlineFetch;
            if(ok)window.fetch=origFetch;
            if(origWsSend&&window.WebSocket.prototype.send===offlineWsSend){
                window.WebSocket.prototype.send=origWsSend;
            }
            try{delete navigator.onLine;}catch(_e){}
            delete window[key];
            window.dispatchEvent(new Event('online'));
            return {restored:ok&&navigator.onLine===true,blocked_fetch:blockedFetch,blocked_ws:blockedWs};
        };
        return window.fetch===offlineFetch&&navigator.onLine===false;
    })("""
        + f"{key},{json.dumps(support_origin)})"
    )


def attach_isolated(evaluate, *, support_frame=None):
    """Inject page-scoped ticket or send-offline faults without altering OS/device network."""

    @asynccontextmanager
    async def fault(kind):
        if kind == "ticket":
            key = json.dumps("__qaTicket" + secrets.token_hex(12))
            arm = """((key,entry,ticket)=>{
                if(window!==top||location.href!==entry||document.visibilityState!=='visible'||
                   window[key]||typeof AbortSignal.abort!=='function')return false;
                const original=window.fetch;
                let requests=0, aborted=0;
                function intercept(input, options) {
                    const url=new URL(input instanceof Request?input.url:input,document.baseURI);
                    if(location.href!==entry||document.visibilityState!=='visible'||
                       url.origin+url.pathname!==ticket||++requests!==1)
                        return original.apply(this,arguments);
                    const signal=AbortSignal.abort();
                    return original.call(this,input,{...options,signal}).catch(error=>{
                        if(error.name==='AbortError')aborted++;
                        throw error;
                    });
                }
                window[key]=()=>{
                    const bound=window.fetch===intercept;
                    if(bound)window.fetch=original;
                    delete window[key];
                    return bound&&location.href===entry&&requests===1&&aborted===1;
                };
                window.fetch=intercept;
                return window.fetch===intercept;
            })"""
            verified = False
            try:
                if await evaluate(f"{arm}({key},{json.dumps(ENTRY)},{json.dumps(TICKET)})") is not True:
                    raise ValueError("unbound Safari ticket")
                yield lambda: int(verified)
            finally:
                verified = await evaluate(f"window[{key}]?.()===true") is True
            return

        if kind == "offline" and support_frame is not None:
            host_key = json.dumps("__qaHostOffline" + secrets.token_hex(12))
            frame_key = json.dumps("__qaFrameOffline" + secrets.token_hex(12))
            support_origin = care_portal_url().rstrip("/")
            stats = {"restored": False, "blocked_fetch": 0, "blocked_ws": 0}
            armed_host = False
            armed_frame = False
            try:
                if await evaluate(_arm_page_offline_flag(host_key, ENTRY)) is not True:
                    raise ValueError("unbound Safari host offline")
                armed_host = True
                if await support_frame(_arm_frame_offline_script(frame_key, support_origin)) is not True:
                    raise ValueError("unbound Safari support frame offline")
                armed_frame = True
                yield lambda: stats["blocked_fetch"] + stats["blocked_ws"]
            finally:
                if armed_frame:
                    res = await support_frame(f"window[{frame_key}]?.()")
                    if isinstance(res, dict):
                        stats.update(res)
                if armed_host:
                    await evaluate(f"window[{host_key}]?.()===true")
            return

        raise ValueError("unsupported Safari fault")

    evaluate.care_fault = fault
    evaluate.fault_modes = {"ticket", "offline"} if support_frame is not None else {"ticket"}
    evaluate.ticket_fault = "safari_fetch_abort"
    if support_frame is not None:
        evaluate.offline_mechanism = "safari_frame_offline"
