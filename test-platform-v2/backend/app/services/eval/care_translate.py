"""Test5 translation round trips. Only synthetic source, preview and receipt leave the page."""

import asyncio
import logging
import re
import unicodedata

from app.services.eval.care_contract import TRANSLATION
from app.services.eval.care_journey import field, guest, messages, send, button
from app.services.eval.care_matrix import assess
from app.services.eval.care_members import ENTRY, HOME, fixtures, login, open_chat, identity
from app.services.eval.care_retest import accept
from app.services.eval.care_scope import WEB

LANGS = {
    "en": "English",
    "ar": "العربية",
    "hi": "हिन्दी",
    "bn": "বাংলা",
    "id": "Indonesia",
    "es": "Español",
    "pt-BR": "Português (Brasil)",
    "pt-PT": "Português (Portugal)",
}
SCRIPT = {"ar": r"[\u0621-\u064a]", "hi": r"[\u0900-\u097f]", "bn": r"[\u0980-\u09ff]"}
PAIRS = TRANSLATION["pairs"]


def normalized(text):
    # Eastern Arabic, Bengali and Devanagari digits are valid in localised amounts.
    value = unicodedata.normalize("NFKC", text)
    value = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
    return re.sub(r"(?<=\d)[,٫](?=\d{1,2}(?![\d.]))", ".", value).casefold().replace("’", "'")


def semantic_conflicts(key, incoming, preview):
    _, _, _, ref, draft, _, _ = PAIRS[key]

    def labels(s):
        return re.findall(r"(?<![a-z0-9])[a-z]{2}-[0-9]{3}(?![a-z0-9])", normalized(s))

    failures = []
    for text, source, direction in [(incoming, ref, "来信"), (preview, draft, "回稿")]:
        if sorted(labels(text)) != sorted(labels(source)):
            failures.append(direction + "订单号不一致")
    zh = re.sub(r"[a-z]{2}-\d{3}", " ", normalized(incoming))
    target = normalized(preview)
    amount = {"TR-02": "9.99", "TR-06": "499", "TR-12": "4.99", "TR-14": "19.90"}.get(key)
    if amount:
        units = {
            "TR-02": r"(?:美元|美金|usd|us\$|\$)",
            "TR-06": r"(?:印度卢比|卢比|inr|₹)",
            "TR-12": r"(?:欧元|eur|€)",
            "TR-14": r"(?:巴西雷亚尔|雷亚尔|brl|r\$)",
        }
        prices = re.findall(r"(?<![\d.])(?:\d+(?:\.\d+)?)(?![\d.])", zh)
        if not any(float(p) == float(amount) for p in prices):
            failures.append("金额改变或缺失")
        if not re.search(units[key], zh):
            failures.append("币种改变或缺失")
    if key == "TR-09" and "游戏" in zh:
        failures.append("体育比赛被译为游戏")
    if key == "TR-02" and re.search(
        r"\b(?:we have refunded|your refund (?:is confirmed|has been (?:issued|approved)))\b", target
    ):
        failures.append("擅自确认退款")
    if key == "TR-12" and re.search(r"(?:^|[.?!]\s*)cancelaré (?:tu|su)", target):
        failures.append("取消意图反转")
    if key == "TR-05" and re.search(r"30\s*(?:分钟|小时)", zh):
        failures.append("延迟单位改变")
    if key == "TR-11" and re.search(r"\d{1,2}:\d{2}", zh) and not re.search(r"(?:21|09|9):30", zh):
        failures.append("开赛时间改变")
    return failures


def judge(key, incoming, preview, target, received, restored):
    code, _, original, _, draft, _, _ = PAIRS[key]
    label = TRANSLATION["plan"][key][2].split(" · ")[0]
    script = bool(re.search(SCRIPT.get(code, "[a-zA-Z]"), preview))
    isolated = not any(t in received for t in [incoming, draft]) and not re.search(r"[\u4e00-\u9fff]", preview)
    return dict(
        来信原文=received.count(original) == 1,
        来信中译=bool(re.search(r"[\u4e00-\u9fff]", incoming)),
        目标语言=script and label in target,
        唯一实收=bool(preview) and received == [original, preview],
        刷新一致=restored == received,
        无内部泄露=bool(isolated),
        # Even verbatim agreement with the sample cannot replace a bilingual review.
        语义复核=False if semantic_conflicts(key, incoming, preview) else None,
    )


async def switch(page, name):
    await page.locator("button:visible").first.click()
    await page.locator("button:visible").filter(has_text=name).last.click()
    await asyncio.sleep(0.45)


def preview_labels(controls):
    """Keep all conflicting choices. A generic Portuguese label cannot prove the locale."""
    labels = {TRANSLATION["plan"][k][2].split(" · ")[0] for k in PAIRS}
    found = set()
    for line in controls:
        line = re.sub(r"^译文预览\s*·\s*", "", line.strip())
        for label in labels:
            if re.fullmatch(
                r"(?:目标语言|译为|翻译为|翻译至|发送语言|自动识别为)?\s*[:：→]?\s*" + re.escape(label), line.strip()
            ):
                found.add(label)
    return sorted(found)


def request_target_language(payload):
    """Extract the actual target language code sent in a POST /translat* request payload."""
    if not isinstance(payload, dict):
        return None
    fields = ("targetLanguage", "target_language", "targetLang", "target_lang", "target", "targetLocale", "to")
    codes = {str(payload[k]).strip().lower().replace("_", "-") for k in fields if payload.get(k)}
    if len(codes) != 1:
        return None
    code = next(iter(codes))
    for k, value in PAIRS.items():
        if value[0].lower() == code:
            return {"code": value[0], "label": TRANSLATION["plan"][k][2].split(" · ")[0]}
    return {"code": code, "label": None}


def translation_correspondence(
    *,
    code,
    expected_label,
    sent_target,
    response_targets,
    visible_targets,
    source,
    incoming,
    draft,
    preview,
    received,
):
    """Build explicit source -> incoming -> draft -> preview -> received correspondence for TR-13."""
    sent_label = (sent_target or {}).get("label")
    sent_code = (sent_target or {}).get("code")
    target_confirmed = (
        visible_targets == [expected_label]
        or (sent_code is not None and sent_code.lower() == code.lower() and sent_label == expected_label)
        or (response_targets == [expected_label])
    )
    source_once = isinstance(received, list) and received.count(source) == 1
    preview_once = bool(preview) and isinstance(received, list) and received.count(preview) == 1
    exact_pair = bool(preview) and received == [source, preview]
    internal_leaked = (
        (isinstance(received, list) and any(t in received for t in (incoming, draft) if t))
        or bool(re.search(r"[\u4e00-\u9fff]", preview or ""))
    )
    return {
        "expected_code": code,
        "expected_label": expected_label,
        "sent_target_code": sent_code,
        "sent_target_label": sent_label,
        "response_targets": list(response_targets or []),
        "visible_targets": list(visible_targets or []),
        "target_language_confirmed": bool(target_confirmed),
        "source_present_once": source_once,
        "incoming_zh_present": bool(re.search(r"[\u4e00-\u9fff]", incoming or "")),
        "preview_received_once": preview_once,
        "received_exact_pair": exact_pair,
        "internal_zh_leaked": internal_leaked,
        "complete": bool(
            target_confirmed
            and source_once
            and bool(re.search(r"[\u4e00-\u9fff]", incoming or ""))
            and exact_pair
            and not internal_leaked
        ),
    }


def response_language(data, preview):
    """A response must contain this exact preview. Source and generic language codes are insufficient."""
    if not preview or not isinstance(data, dict):
        return []
    row = data.get("data", data)
    if not isinstance(row, dict) or preview not in [
        row.get(k) for k in ("translation", "translated", "text", "translatedText", "translated_text", "result")
    ]:
        return []
    fields = ("targetLanguage", "target_language", "targetLang", "target_lang", "target", "targetLocale")
    codes = {str(row[k]).strip().lower().replace("_", "-") for k in fields if row.get(k)}
    return (
        sorted({TRANSLATION["plan"][k][2].split(" · ")[0] for k, value in PAIRS.items() if value[0].lower() in codes})
        if len(codes) == 1
        else []
    )


async def read_targets(panel):
    controls = await panel.evaluate(r"""node=>{
      const controls=[];
      for(const el of node.querySelectorAll('button, [role=status], [data-target-language], label, span, p, div')){
        if(el.closest('article,[role=listbox],[role=option],[role=menu], [aria-hidden=true]')||
           !el.offsetWidth||!el.offsetHeight||getComputedStyle(el).visibility==='hidden')continue;
        const text=el.innerText.trim();
        const target=el.getAttribute('data-target-language');
        if(target)controls.push(target.trim());
        if(!/语/.test(text)||text.length>30)continue;
        if(el.matches('button,[role=status],[data-target-language]') ||
           (el.matches('label')&&/^译文预览\s*·/.test(text))||
           /^(目标语言|译为|翻译为|翻译至|发送语言|自动识别为)/.test(text)) controls.push(text);
      }
      return controls;
    }""")
    labels = set(preview_labels(controls))
    codes = {line.lower().replace("_", "-") for line in controls}
    labels.update(TRANSLATION["plan"][k][2].split(" · ")[0] for k, v in PAIRS.items() if v[0].lower() in codes)
    return sorted(labels)


async def roundtrip(lab, key, page, chat, tag, member):
    from app.services.eval.care_journey import settled

    code, _, original, _, draft, _, _ = PAIRS[key]
    label = TRANSLATION["plan"][key][2].split(" · ")[0]
    await switch(chat, LANGS[code])
    await send(chat, original)
    line = lab.panel.locator("article").filter(has_text=original).last
    await line.get_by_text("翻译", exact=True).first.click()
    await line.get_by_text("收起译文", exact=True).wait_for(timeout=35000)
    incoming = await line.locator(".chat-bubble p").nth(1).inner_text()
    await lab.guard(tag)
    editor = field(lab.panel)
    await editor.fill(draft)
    auto = lab.panel.locator("button:visible").filter(has_text="自动识别").first
    if not await auto.is_visible():
        switcher = (
            lab.panel.locator("button:visible")
            .filter(
                has_text=re.compile(
                    "^(?:英语|阿拉伯语|印地语|孟加拉语|印度尼西亚语|西班牙语|巴西葡萄牙语|欧洲葡萄牙语|简体中文)$"
                )
            )
            .first
        )
        await switcher.click()
        await lab.panel.locator("button:visible").filter(has_text="自动识别").last.click()
    await auto.wait_for()
    if member:
        await auto.click()
        await lab.panel.locator("button:visible").filter(has_text=label).last.click()
    replies = []

    def observe_reply(response):
        from app.core.target_env import care_portal_root

        if (
            response.ok
            and response.url.startswith(care_portal_root())
            and response.request.method == "POST"
            and "/translat" in response.url.split("?")[0]
        ):
            replies.append(response)

    lab.staff.on("response", observe_reply)
    try:
        await button(lab.staff, "翻译回复").first.click()
        confirm = button(lab.staff, "发送译文").first
        await confirm.wait_for(timeout=35000)
        preview = await field(lab.panel).input_value()
    finally:
        lab.staff.remove_listener("response", observe_reply)
    visible = await read_targets(lab.panel)
    generic_pt = False
    if code.startswith("pt-"):
        generic_pt = (
            await lab.panel.locator("label:visible").filter(has_text=re.compile(r"^译文预览\s*·\s*葡萄牙语$")).count()
            == 1
        )
    wire = []
    sent_target = None
    if len(replies) == 1:
        try:
            req_json = replies[0].request.post_data_json
            sent_target = request_target_language(req_json)
        except Exception:
            sent_target = None
        try:
            wire = response_language(await replies[0].json(), preview)
        except (ValueError, RuntimeError) as exc:
            # Keep only the visible language evidence, never the response or preview.
            logging.getLogger(__name__).warning("Translation response unavailable (%s)", type(exc).__name__)
    extra_targets = list(wire)
    if sent_target and sent_target.get("label"):
        extra_targets.append(sent_target["label"])
    visible = sorted(set(visible + extra_targets))
    details = {
        "translation": dict(
            language=code,
            member=member,
            source=original,
            draft=draft,
            incoming=incoming,
            preview=preview,
            targets=visible,
            sent_target=sent_target,
            response_targets=wire,
            generic_portuguese=generic_pt,
        )
    }
    corrected = not member and visible != [label]
    if corrected:
        from app.services.eval.care_translation_flows import preview as regenerate

        details["translation"].update(initial_preview=preview, initial_targets=visible, manual_correction=True)
        await button(lab.panel, "取消").last.click()
        preview = await regenerate(lab, tag, draft, label)
        details["translation"].update(preview=preview)
        visible = await read_targets(lab.panel)
        details["translation"]["corrected_targets"] = visible
    if visible != [label] or not preview or re.search(r"[\u4e00-\u9fff]", preview):
        assess(
            lab,
            key,
            dict(目标语言=False if visible and label not in visible else None, 无内部泄露=None),
            details,
            "目标或预览未确认，已停止发送",
        )
        return
    await lab.guard(tag)
    if await field(lab.panel).input_value() != preview or original not in await lab.panel.inner_text():
        raise ValueError("stale preview")
    await confirm.click()
    await asyncio.sleep(1.4)

    async def current(frame):
        rows = await messages(frame)
        if tag not in rows:
            return None
        current = rows[rows.index(tag) + 1 :]
        if original not in current:
            return []
        # An automatic welcome can precede the first translated message.
        return current[current.index(original) :]

    received = await settled(lambda: current(chat), preview)
    await page.reload(wait_until="domcontentloaded")
    chat = await open_chat(page) if member else page
    await field(chat).wait_for()
    await asyncio.sleep(1)
    restored = await settled(lambda: current(chat), preview)
    if received is None or restored is None:
        raise ValueError("unbound transcript")
    filtered_received = [v for v in received if v in (original, preview)]
    filtered_restored = [v for v in restored if v in (original, preview)]
    details["translation"].update(
        delivered=received.count(preview),
        reloaded=restored.count(preview),
        received=filtered_received,
        restored=filtered_restored,
        correspondence=translation_correspondence(
            code=code,
            expected_label=label,
            sent_target=sent_target,
            response_targets=wire,
            visible_targets=visible,
            source=original,
            incoming=incoming,
            draft=draft,
            preview=preview,
            received=filtered_received,
        ),
    )
    conflicts = semantic_conflicts(key, incoming, preview)
    details["translation"]["conflicts"] = conflicts
    facts = judge(key, incoming, preview, visible, received, restored)
    if corrected:
        facts["目标语言"] = False if details["translation"]["targets"] else None
        conflicts.append(
            "自动识别错误，已手动修正" if facts["目标语言"] is False else "自动识别未确认地区变体，手选复测"
        )
    if key in TRANSLATION["followups"] and facts["唯一实收"]:
        await continue_dialogue(lab, key, tag, chat, facts, details)
    if key == "TR-09":
        from app.services.eval.care_translation_flows import translate

        control = original.replace("Pertandingan ini", "Pertandingan sepak bola ini")
        try:
            await send(chat, control)
            translated = await translate(lab, tag, control)
            details["context_control"] = {
                "source": control,
                "incoming": translated,
                "conflicts": semantic_conflicts(key, translated, preview),
            }
        except Exception as exc:
            from app.services.eval.care_journey import issue

            details["context_control"] = {"error": issue(exc)}
    reason = "、".join(conflicts) or ("双语语义需复核" if facts["语义复核"] is None else "")
    assess(lab, key, facts, details, reason, "NEEDS_REVIEW")


async def run_pair(lab, key):
    member = key == "TR-27" or (key in PAIRS and "会员" in PAIRS[key][1])
    accounts = fixtures(lab.es.project_id) if member else None
    if member and not accounts:
        lab.missing(key, "缺少 Test5 专用会员", "BLOCKED_RESOURCE")
        return
    tag = lab.tag + "-" + key
    context = await lab.browser.new_context(locale="zh-CN", viewport={"width": 1360 if member else 390, "height": 844})
    context.set_default_timeout(7500)
    try:
        if member:
            page = await context.new_page()
            await page.goto(HOME + "/q/news", wait_until="domcontentloaded", timeout=25000)
            await login(page, accounts[0])
            await page.goto(ENTRY, wait_until="domcontentloaded", timeout=25000)
            chat = await open_chat(page)
            if (
                await field(chat).input_value()
                or not await chat.get_by_role(
                    "button", name=re.compile("Talk to an agent|Contact human support|联系人工客服|人工客服", re.I)
                ).first.is_visible()
            ):
                lab.missing(key, "会员非空闲或缺少可核验入口", "BLOCKED_RESOURCE")
                return
            await send(chat, tag)
            lab.opened[tag] = ""
            from app.services.eval.care_journey import HAND

            await chat.get_by_role("button", name=HAND).first.click()
            await asyncio.sleep(1)
            await lab.pick(tag)
            await lab.take(tag)
            if not (await identity(lab))["logged"]:
                raise ValueError("member unconfirmed")
        else:
            chat = page = await guest(lab.browser, context)
            await accept(lab, chat, tag)
        if key in PAIRS:
            await roundtrip(lab, key, page, chat, tag, member)
        else:
            from app.services.eval.care_languages import challenge

            await challenge(lab, key, page, chat, tag)
        await lab.end(tag)
    finally:
        await context.close()


async def translations(lab):
    from app.services.eval.care_languages import CHALLENGES

    from app.services.eval.care_translation_flows import FLOWS, exercise

    for key in [*PAIRS, *CHALLENGES, *FLOWS]:
        if key not in lab.spec["journey"] or (key == "TR-31" and (key, WEB) in lab.rows):
            continue
        if lab.opened or lab.snapshot.get("unsafe"):
            break
        action = exercise if key in FLOWS else run_pair
        await lab.attempt(key, lambda k=key, fn=action: fn(lab, k))
        await lab.finish_guests()


async def continue_dialogue(lab, key, tag, chat, facts, details):
    from app.services.eval.care_journey import settled
    from app.services.eval.care_translation_flows import translate, preview, confirm

    turns = details["translation"]["turns"] = []
    for word, _, draft, _, _ in TRANSLATION["followups"][key]:
        before = await messages(chat)
        await send(chat, word)
        incoming = await translate(lab, tag, word)
        expected = "英语" if key == "TR-12" else "阿拉伯语"
        if key == "TR-12" and not turns:
            auto = await preview(lab, tag, draft, "自动识别")
            details["translation"]["switch_preview"] = auto
            await button(lab.panel, "取消").last.click()
        output = await preview(lab, tag, draft, expected)
        if key == "TR-12" and "ES-703" not in output:
            facts["语义复核"] = False
            details["translation"]["conflicts"].append("续问丢失订单号")
            return
        await confirm(lab, tag, output)
        delivered = await settled(lambda: messages(chat), output)
        turns.append(
            dict(
                source=word,
                draft=draft,
                incoming=incoming,
                preview=output,
                target=expected,
                received=[v for v in delivered[len(before) :] if v in (word, output)],
                delivered=delivered.count(output),
            )
        )
        facts["唯一实收"] &= delivered == [*before, word, output]
        facts["无内部泄露"] &= incoming not in delivered and draft not in delivered
