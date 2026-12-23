"""Read only explicit visible counters. An absent badge is never a numeric zero."""

import asyncio
import json

UNREAD = r"""root=>{
 const candidates=[...root.querySelectorAll(
   '[class*=unread i],[aria-label*=unread i],[aria-label*=未读],[data-unread-count],[data-unread],'+
   '[title*=未读],[title*=unread i],[role=status],[aria-live],button,[role=button]')];
 const extra=[...root.querySelectorAll('div,span')].filter(el=>
   !el.children.length&&/^\s*(?:\d{1,5}\s*条新消息|\d{1,5}\s+new messages?)\s*$/i.test(el.textContent)
   && !el.closest('button,[role=button],[role=status],[aria-live],[class*=unread i]'));
 candidates.push(...extra);
 const values=[];
 for(const el of candidates){
   if(!el.getClientRects().length||getComputedStyle(el).visibility==='hidden'||
      el.closest('article,[aria-hidden=true]'))continue;
   const labels=[el.innerText,el.getAttribute("aria-label"),el.title,
                 el.dataset.unreadCount,el.dataset.unread].filter(Boolean);
   const marked=el.matches('[class*=unread i],[data-unread-count],[data-unread]')||
     labels.some(t=>/未读|unread|新消息|new messages?/i.test(t));
   if(!marked)continue;
   const nums=[];
   for(let s of labels){
     s=s.trim();
     if(/^(?:暂无未读消息|无未读消息|no unread messages)$/i.test(s))nums.push(0);
     const count=s.replace(/^(?:未读(?:消息)?|新消息|(?:unread|new)(?: messages?)?)\s*[:：]?\s*/i,'')
        .replace(/\s*(?:条未读(?:消息)?|条新消息|(?:unread|new) messages?|unread)$/i,'');
     const m=count.match(/^(\d{1,5})$/);
     if(m)nums.push(Number(m[1]));
   }
   if(new Set(nums).size!==1)return null;
   values.push(nums[0]);
 }
 if(root===document.body && !values.length){
   const title=document.title.trim();
   const prefix=title.split(/\s+[-·|]\s+/)[0];
   const count=prefix.replace(/^[（(【\[]/,'').replace(/[）)】\]]$/,'');
   const m=count.match(/^(\d{1,5})\s*(?:条新消息|条未读(?:消息)?|unread messages?|new messages?)$/i);
   if(m)return Number(m[1]);
 }
 return values.length===1?values[0]:null
}"""


# Stay on B's transcript. Sample before and after the late reply to A while
# the B control is still visible in history and before ending either chat.
# Some mobile layouts scroll a parent of the transcript, not the article list.
SCROLLER = """()=>{
 const rows=document.querySelectorAll('.transcript');
 if(rows.length!==1||!rows[0].clientHeight)return null;
 for(let el=rows[0];el&&el!==document.body;el=el.parentElement){
   if(el.clientHeight&&el.scrollHeight-el.clientHeight>=160&&
      /^(auto|scroll|overlay)$/.test(getComputedStyle(el).overflowY))return el;
 }
 return null
}"""

SCROLL = (
    """()=>{
 const el=("""
    + SCROLLER
    + """)();
 if(!el)return false;
 el.scrollTop=0;return el.scrollHeight-el.clientHeight-el.scrollTop>=80
}"""
)


def reader(marker, *, detailed=False):
    return (
        """()=>{
    const measured="""
        + json.dumps(detailed)
        + """;
    const el=("""
        + SCROLLER
        + """)();
    const rows=document.querySelectorAll('.transcript');
    if(!el||el.scrollHeight-el.clientHeight-el.scrollTop<80)return measured?{off_bottom:false}:null;
    const matches=[...rows[0].querySelectorAll('article')].filter(e=>e.innerText.includes("""
        + json.dumps(marker)
        + """));
    if(matches.length!==1)return measured?{off_bottom:true,matches:matches.length}:null;
    const value=("""
        + UNREAD
        + """)(document.body);
    return measured?{off_bottom:true,matches:1,value}:value
    }"""
    )


async def counter_pair(evaluate, reply, marker, late, *, evidence=None):
    if evidence is None:
        evidence = {}
    evidence["scrolled"] = False
    if not await evaluate(SCROLL):
        await late()
        return None
    evidence["scrolled"] = True
    await asyncio.sleep(0.4)
    await reply(marker)
    read = reader(marker, detailed=True)

    async def sample(phase):
        data = await evaluate(read)
        if not isinstance(data, dict):
            return data
        matches = data.get("matches")
        bound = type(matches) is int and matches == 1 and data.get("off_bottom") is True
        value = data.get("value")
        readable = bound and type(value) is int and value >= 0
        evidence[phase] = dict(off_bottom=data.get("off_bottom") is True, single_control=bound, readable=readable)
        return value if readable else None

    before = None
    for _ in range(6):
        await asyncio.sleep(0.3)
        before = await sample("before")
        if type(before) is int and before > 0:
            break
    await late()
    await asyncio.sleep(1.2)
    after = await sample("after")
    evidence["positive_control"] = type(before) is int and before > 0
    evidence["after_readable"] = type(after) is int
    return [before, after] if type(before) is int and before > 0 and type(after) is int else None


def select_pair(baseline, desk):
    # A directly observed change must not be hidden by a later positive control.
    control = (desk or {}).get("client_control")
    if None not in baseline and baseline[0] != baseline[1]:
        return baseline
    return control or baseline


def unread_control_summary(pair, evidence=None):
    """Report positive unread control provenance without fabricating zero from absent badges."""
    ev = evidence if isinstance(evidence, dict) else {}
    valid = (
        isinstance(pair, list)
        and len(pair) == 2
        and all(type(v) is int and v >= 0 for v in pair)
    )
    before_pos = valid and pair[0] > 0
    return {
        "pair": list(pair) if valid else None,
        "positive_control_verified": bool(before_pos or ev.get("positive_control") is True),
        "after_readable": bool(valid or ev.get("after_readable") is True),
        "delta": (pair[1] - pair[0]) if valid else None,
        "scrolled": ev.get("scrolled") is True,
    }


# Never count words in a test message, translation or draft as delivery feedback.
PENDING_LABELS = r"""()=>[...document.querySelectorAll('p,span,small,button,div,[role=status],[role=alert]')]
 .filter(e=>!e.children.length&&e.getClientRects().length&&getComputedStyle(e).visibility==='visible'
 &&!e.closest('article .chat-bubble,.chat-bubble,[contenteditable=true],[aria-hidden=true],[inert]')
 &&(!e.closest('article')||e.matches('button,[role=status],[role=alert],[data-status]'))
 &&/^(pending|offline|failed|retry|sending|send failed|reconnecting|待发|重试|离线|发送中|重连|失败|发送失败)[. …。]*$/i
 .test(e.innerText.trim())).length"""
