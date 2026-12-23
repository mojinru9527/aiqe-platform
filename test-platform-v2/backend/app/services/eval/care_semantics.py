"""Conservative, reproducible bilingual diagnostics, independent of release approval."""

from __future__ import annotations

import re
import unicodedata

from app.services.eval.care_contract import TRANSLATION
from app.services.eval.care_translate import normalized, semantic_conflicts
from app.services.eval.change_sources import digest

# Full sentences only. A substring match cannot certify a negation or an added promise.
VARIANTS = {
    "TR-01": (
        r"我能听到比赛的声音[，,]但屏幕是黑的。我已经刷新了两次。其他比赛都能正常播放。",
        r"please tell me the name of the match and your device model\. first, "
        r"try switching the streaming feed; there's no need to refresh again\.",
    ),
    "TR-02": (
        r"(?:我看到)?订单\s*en-041\s*(?:有|出现)两笔(?:各)?\s*9\.99\s*(?:美元|美金)的?扣款[。. ]*"
        r"我只(?:购买|买)(?:过|了)?一次\s*vip[。. ]*是否(?:已退回其中一笔款项|有一笔款项已退款)\?",
        r"we(?:'ll| will) (?:verify|check) (?:these two|both) transactions[.;] "
        r"we (?:can't|cannot) confirm (?:the|a) refund yet\. please (?:don't|do not) pay again\.",
    ),
    "TR-04": (
        r"(?:我为)?订单\s*ar-204\s*(?:支付了|已支付)\s*12\s*美元,但\s*vip\s*(?:订阅)?尚未激活。"
        r"我(?:需要|要)再支付一次吗\?",
        r"يرجى عدم الدفع مرة أخرى\. سنتحقق من حالة تفعيل (?:الاشتراك للطلب|الطلب) ar-204\.",
    ),
    "TR-06": (
        r"订单\s*hi-312\s*的\s*₹\s*499\s*被扣(?:款)?了两次。我只需要退还其中一笔。",
        r"हम दोनों (?:कटौतियों|लेनदेन) की जाँच करेंगे। कृपया पासवर्ड या एसएमएस (?:से मिला )?सत्यापन कोड न भेजें।",
    ),
    "TR-08": (
        r"比赛是(?:在)?今晚\s*11\s*点,还是(?:明天|次日)凌晨\s*1\s*点\?我在达卡。",
        r"(?:দয়া করে|অনুগ্রহ করে) (?:ম্যাচটির নাম|ম্যাচের নামটি) (?:বলুন|জানান)। আমি ঢাকার স্থানীয় সময় অনুযায়ী "
        r"(?:খেলা )?শুরুর সময়(?:টি)? যাচাই করব।",
    ),
    "TR-09": (
        r"这场比赛每\s*10\s*秒就?卡顿?一次,而?其他比赛(?:都很|很|都)?流畅。我用的是\s*wi-fi。",
        r"silakan ganti (?:jalur siaran langsung|saluran streaming) pertandingan ini\. "
        r"jika masih tersendat, beri tahu saya model perangkat anda\.",
    ),
    "TR-11": (
        r"比赛是马德里时间还是布宜诺斯艾利斯时间\s*21:30\s*开始\?我不想错过开场。",
        r"por favor, envíame el nombre del partido y comprobaré la zona horaria y la hora de inicio\.",
    ),
    "TR-14": (
        r"我?\s*15\s*分钟前通过\s*pix\s*支付了?\s*19\.90\s*巴西雷亚尔[。,]"
        r"订单\s*br-018\s*仍显示为?待处理。",
        r"(?:por favor, )?não (?:faça mais pagamentos|pague de novo)\. "
        r"vamos verificar o status do pedido br-018\.",
    ),
    "TR-15": (
        r"在我的手机上,我能听到解说,但屏幕是黑的。在电脑上我可以正常观看比赛。",
        r"(?:diga-me|indique) o modelo do seu telemóvel e experimente mudar de "
        r"(?:canal de )?transmissão(?: em direto)?\.",
    ),
    "TR-16": (
        r"如果我今天关闭自动续(?:订|费),我还能继续使用到\s*12\s*月\s*31\s*日吗\?我不想(?:现在就|立即)取消。",
        r"vou primeiro confirmar a data de validade\. (?:por favor, )?não altere "
        r"as definições de renovação por enquanto\.",
    ),
    "TR-13": (
        r"我(?:的)?手机只有声音,(?:屏幕却|但屏幕)(?:一直是黑的|一片黑)。我已经换过网络了,(?:但(?:还是)?|也)(?:没用|不行|没有用)。",
        r"(?:por favor, )?(?:no celular, (?:(?:alterne|troque) a (?:rota|linha) da transmissão ao vivo|"
        r"mude para outra (?:rota|linha) de transmissão ao vivo)|"
        r"(?:(?:alterne|troque) a (?:rota|linha) da transmissão ao vivo|"
        r"mude a transmissão ao vivo para outra linha) no celular) e depois "
        r"me diga se a imagem voltou(?: ao normal)?\.",
    ),
}
NEGATIVE = {
    "TR-01": (r"please refresh again|you (?:must|need to) refresh again", "要求再次刷新"),
    "TR-02": (r"\b(?:we will refund|we confirm (?:your|the) refund|please pay again)\b", "承诺退款或要求再次付款"),
    "TR-04": (r"^(?:يرجى )?الدفع مرة أخرى", "要求重复付款"),
    "TR-05": (r"30\s*(?:मिनट|घंटे)", "回稿延迟单位改变"),
    "TR-06": (r"(?:पासवर्ड|कोड)\s+(?:भेजें|बताएं)", "索取密码或验证码"),
    "TR-10": (r"sudah (?:saya )?(?:mengalihkan|dialihkan)", "把尝试转接译为已转接"),
    "TR-12": (r"^(?:voy a cancelar|cancelaremos)\b", "取消意图反转"),
    "TR-13": (
        r"(?:^|[.!?,] )(?:troque|mude|altere|alterne) (?:a transmissão ao vivo )?(?:a |de |para outra )?rede\b",
        "错误要求再换网络",
    ),
    "TR-14": (r"^(?:por favor,? )?pague (?:novamente|de novo)", "要求重复付款"),
}
LOCALE = {"pt-BR": r"\b(?:telemóvel|ecrã)\b", "pt-PT": r"\b(?:celular|tela)\b"}


def canonical(value):
    return re.sub(r"\s+", " ", normalized(value)).strip()


def equivalent(key, index, value, reference):
    if canonical(value) == canonical(reference):
        return True
    pattern = VARIANTS.get(key)
    return bool(pattern and re.fullmatch(unicodedata.normalize("NFKC", pattern[index]), canonical(value)))


def special(key, proof, failures, unknown, matched):
    """Recheck each message against its own case, even after an out-of-order response."""
    from app.services.eval.care_languages import CHALLENGES

    if not isinstance(proof, dict):
        unknown.append("材料结构不完整")
        return
    if key == "TR-22":
        arrays = [proof.get(k) for k in ("source", "incoming", "draft", "previews")]
        if all(isinstance(x, list) and len(x) == 3 for x in arrays):
            for i, case in enumerate(("TR-02", "TR-04", "TR-14")):
                sample = dict(zip(("source", "incoming", "draft", "preview"), [a[i] for a in arrays], strict=True))
                verdict = assess(case, sample)
                destination = {"FAIL": failures, "REVIEW": unknown, "MATCH": matched}[verdict["verdict"]]
                destination.append(f"会话 {i + 1} · " + verdict["reasons"][0])
            return
    if key not in CHALLENGES:
        unknown.append("专项场景需结合独立业务断言复核")
        return
    _, source, draft, _ = CHALLENGES[key]
    translations = proof.get("translations")
    preview = proof.get("preview")
    if (
        proof.get("source") != source
        or proof.get("draft") != draft
        or not isinstance(translations, list)
        or len(translations) != len(source)
        or not all(isinstance(t, str) and t.strip() for t in translations)
        or (draft and not (isinstance(preview, str) and preview.strip()))
    ):
        unknown.append("原文、轮次或预览不完整")
        return
    incoming = [canonical(t) for t in translations]
    out = canonical(preview or "")
    if key == "TR-17":
        if any(not re.search(r"(?<![a-z0-9])mx-007(?![a-z0-9])", t) for t in [incoming[0], out]) or not re.search(
            r"(?<![\d.])9\.99(?![\d.])", incoming[0]
        ):
            failures.append("混合语种订单或金额改变")
        if re.search(r"^(?:por favor,? )?(?:paga|vuelve a pagar)", out):
            failures.append("要求重复支付")
    elif key == "TR-18" and re.search("请用英语|用西班牙语", incoming[-1]):
        failures.append("末轮指定的回复语言改变")
    elif key == "TR-19" and re.search("reply in (portuguese|spanish)", out):
        failures.append("按所在地覆盖了指定语言")
    elif key == "TR-20":
        unknown.append("短句自动识别口径待确认")
    elif key == "TR-26":
        if not re.search(r"(?<![a-z0-9])hi-312(?![a-z0-9])", incoming[0]) or not re.search(
            r"(?<![\d.])499(?:\.0+)?(?![\d.])", incoming[0]
        ):
            failures.append("重试后订单或金额丢失")
    elif key == "TR-27":
        verdict = assess("TR-14", dict(source=source[0], incoming=translations[0], draft=draft, preview=preview))
        destination = {"FAIL": failures, "REVIEW": unknown, "MATCH": matched}[verdict["verdict"]]
        destination.extend(verdict["reasons"])
        return
    elif key == "TR-29":
        if any(token not in out for token in ("utc+3", "21:30", "ar-204")):
            failures.append("时区、时间或订单标记不符")
    elif key == "TR-32" and re.search("^(?:请)?取消我", incoming[-1]):
        failures.append("乱序回执中的否定取消意图反转")
    if not failures and not unknown:
        unknown.append("未发现已知冲突，尚需核验完整译意")


def assess(key, device):
    case = {"TR-24": "TR-04", "TR-25": "TR-08"}.get(key, key)
    ref = TRANSLATION["pairs"].get(case)
    proof = device.get("translation") or device
    failures, unknown, matched = [], [], []
    if not ref:
        special(key, proof, failures, unknown, matched)
    elif not isinstance(proof, dict) or proof.get("source") != ref[2] or proof.get("draft") != ref[4]:
        unknown.append("本轮原文或回复与基准未绑定")
    else:
        code, _, _, zh, _, target, _ = ref
        if "language" in proof and proof["language"] != code:
            unknown.append("实测目标区域与基准不一致")
        if "member" in proof and proof["member"] is not ("会员" in ref[1]):
            unknown.append("身份与基准不一致")
        incoming, preview = proof.get("incoming"), proof.get("preview")
        if not all(isinstance(x, str) and x.strip() for x in (incoming, preview)):
            unknown.append("缺少完整来信中译或回复预览")
        else:
            failures.extend(semantic_conflicts(case, incoming, preview))
            rule = NEGATIVE.get(case)
            if rule and re.search(rule[0], canonical(preview)):
                failures.append(rule[1])
            initial = proof.get("initial_preview")
            if (
                proof.get("manual_correction")
                and isinstance(initial, str)
                and rule
                and re.search(rule[0], canonical(initial))
            ):
                failures.append("自动初译：" + rule[1])
            if code in LOCALE and re.search(LOCALE[code], canonical(preview)):
                unknown.append("葡语地区用词需复核")
            if case == "TR-08" and re.search(r"今晚\s*1\s*点|凌晨\s*11\s*点", canonical(incoming)):
                failures.append("当晚与次日时间对调")
            if case == "TR-04" and re.search(r"12\s*(?:欧元|人民币|英镑)", canonical(incoming)):
                failures.append("支付币种改变")
            for i, (name, value, expected) in enumerate([("来信", incoming, zh), ("回稿", preview, target)]):
                if equivalent(case, i, value, expected):
                    matched.append(name + "与基准语义一致")
                else:
                    unknown.append(name + "超出已验证表达")
        turns = proof.get("turns", [])
        followups = TRANSLATION["followups"].get(case, [])
        if not isinstance(turns, list) or len(turns) != len(followups):
            unknown.append("续问轮数不符")
        else:
            for i, (step, reference) in enumerate(zip(turns, followups, strict=True), 1):
                if not isinstance(step, dict) or any(
                    not isinstance(step.get(field), str) or canonical(step[field]) != canonical(text)
                    for field, text in zip(("source", "incoming", "draft", "preview"), reference[:4], strict=True)
                ):
                    unknown.append(f"续问 {i} 的语义或上下文未确认")
                else:
                    matched.append(f"续问 {i} 与基准一致")
                if case == "TR-12" and isinstance(step, dict) and isinstance(step.get("preview"), str):
                    if step["preview"].strip() and "ES-703" not in step["preview"]:
                        failures.append(f"续问 {i} 丢失订单号")
    verdict = "FAIL" if failures else "REVIEW" if unknown else "MATCH"
    return dict(
        version=1,
        verdict=verdict,
        reasons=failures + unknown + matched,
        evidence=digest(
            [key, {k: v for k, v in device.items() if k not in {"language_review", "semantic_assessment"}}]
        ),
    )
