"""Optional WebKit request-stage fault, scoped to one page and the Test5 ticket endpoint."""

import asyncio
import re
from contextlib import asynccontextmanager

from app.qa_agent.care_faults import ENTRY, TICKET


def attach(evaluate, send, methods):
    @asynccontextmanager
    async def fault(kind):
        event = "Network.requestIntercepted"
        if (
            kind != "ticket"
            or event in methods
            or not await evaluate("location.href==='" + ENTRY + "'&&document.visibilityState==='visible'")
        ):
            raise ValueError("unbound WebKit interception")
        pattern = {
            "url": "^" + re.escape(TICKET) + r"(?:\?.*)?$",
            "stage": "request",
            "isRegex": True,
            "caseSensitive": True,
        }
        hits = []
        tasks = []

        async def handle(params):
            key = params["requestId"]
            if params["request"]["url"].partition("?")[0] == TICKET:
                await send("Network.interceptRequestWithError", requestId=key, errorType="General")
                hits.append(1)
            else:
                await send("Network.interceptContinue", requestId=key, stage="request")

        def intercepted(message):
            tasks.append(asyncio.create_task(handle(message["params"])))

        methods[event] = intercepted
        try:
            await send("Network.setInterceptionEnabled", enabled=True)
            try:
                await send("Network.addInterception", **pattern)
                try:
                    yield lambda: len(hits)
                finally:
                    await send("Network.removeInterception", **pattern)
            finally:
                await send("Network.setInterceptionEnabled", enabled=False)
        finally:
            methods.pop(event, None)
            await asyncio.gather(*tasks)

    evaluate.care_fault = fault
    evaluate.fault_modes = {"ticket"}


def attach_isolated(evaluate):
    """Abort one real fetch in the owned Safari document, leaving retry untouched."""
    import json
    import secrets

    @asynccontextmanager
    async def fault(kind):
        if kind != "ticket":
            raise ValueError("unsupported Safari fault")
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

    evaluate.care_fault = fault
    evaluate.fault_modes = {"ticket"}
    evaluate.ticket_fault = "safari_fetch_abort"
