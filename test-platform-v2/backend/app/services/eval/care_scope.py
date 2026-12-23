"""Decide which roles may act before choosing checks. Never use model text as actions or URLs."""

from __future__ import annotations
import re

from app.core.target_env import target_web_url
from app.services.eval.planning import CHANNELS
from app.services.eval.requirements import clauses

WEB = CHANNELS[1]
HOME = target_web_url()
ENTRY = HOME + "/customer-service"
MEMBER = {
    "MEM-01": "主站匿名咨询和排队留言在接手后可追溯",
    "MEM-02": "同浏览器登录后访客记录逐条合并，不重复排队",
    "MEM-03": "工作台会员身份、昵称、头像、登录状态可核对",
    "MEM-04": "接待人不变，登录后继续双向交流",
    "MEM-05": "既有会员记录与新访客消息合并，刷新不重复",
    "MEM-06": "会员退出时旧窗口关闭，重开不泄露旧正文",
    "MEM-07": "同浏览器换号后 A 与 B 正文隔离",
    "MEM-08": "同会员在另一设备恢复本人消息与离线回复",
    "MEM-09": "网络恢复后重开，已合并消息不重不丢",
    "MEM-10": "会员关联过程记录未发草稿去向，保留策略需确认",
}
HISTORY = "AUTH-09 MSG-02 VIEW-04 OPEN-07 DESK-05 HIST-04 HIST-07 IM-04".split()
# These require a specific operation, not an incidental mention of a screen.
SEMANTICS = {
    r"退出.*(标签|窗口|页面|旧消息|聊天记录)|多(页|标签|窗口).*退出": "AUTH-09",
    r"退出.*(刷新|返回)": "AUTH-08",
    r"超长|超限|2001": "MSG-02 MSG-03",
    r"草稿.*(切换|会话)|切换.*草稿": "DESK-05",
    r"翻页|上翻": "HIST-04 HIST-07",
    r"双击.*(问题|提问)|快捷问题": "OPEN-07",
    r"多字节|组合表情": "IM-04",
    r"越界|窄屏": "VIEW-04",
    r"双向|收发|消息.*(?:重复|丢失)": "CARE-CHAT",
    r"重连|恢复消息": "REST-02",
    r"排队留言": "WAIT-02",
    r"多访客|访客隔离": "OPEN-01 WAIT-04 DESK-04",
    r"工作台.*登录": "AUTH-04",
}
READ_ONLY = (
    r"只读|只(?:浏览|看|查看|检查|核对|验证|测)|仅(?:浏览|看|查看|检查|核对|验证|"
    r"测|探测)|浏览.{0,8}入口|暂(?:缓|停|不)|跳过|勿|无需|无须|只做|禁止操作|"
    r"禁止写|不写|不开启|不执行|read[ -]?only|dry.?run|donot|"
    r"without|仅限"
)
DENY = (
    r"(?:不|禁|别|避免|禁止|不可|不得|不能|不要|拒绝|排除|关闭)(?:要|能|得|允许|"
    r"可|做|测试|进行|实际|真的|去|再|自动|发起|点击|创建|触发|直接|执行|"
    r"向客服){0,4}(?:转|发|操作|接|入队|排队|写|登录|登出|退出|提交|消息|人工|"
    r"会话|调用|修改|建立)"
)
CONFLICT = r"默认(?:是|为|直接|进入)?(?:人工|排队|等待)|(?:文字|消息).{0,5}自动(?:排队|转人工)|不要机器人|无机器人"
ENV = r"(?:test|测试环境|测试)\s*[-_]?\s*(?!5(?!\d))\d+|生产|线上|正式环境|prod(?:uction)?|staging|预发布|https?://"
SCOPE = (
    r"(?:(?>允许沿用空闲测试访客复测|对照基准|请|按|依据|最新|需求|在|使用|连接|对|进行|验证|核验|测试5|"
    r"测试|复测|及|与|和|含|包括|、|的|检查|回归|通过|Test5|CamelLive|"
    r"Camel|客服|系统|V3|全量|完整|评测|验收|访客端?|独立站?|主站|接入|悬浮窗|"
    r"Konfi|工作台|机器人|默认|人工接待|转人工|排队|双向|消息|IM|重连|恢复|归档|"
    r"坐席|退出|多标签|四端|接口|API|Web|Android|iOS|实机|真机|放行建议|"
    r"给出|状态|结束|受控专项|专项|换号|会员关联|历史合并|账号隔离|跨设备|断线|在线支持|直达入口|"
    r"对照基准|多角色|双访客|授权|执行|收发|不得重复|不能重复|不重复|不得丢失|不得丢失或重复|其他标签|不能再显示原消息|后|"
    r"只读|全链路))+"
)


PAIR = set("MSG-04 MSG-05 REST-01 HIST-02".split())
FAULT = set("IM-01 IM-02 IM-05 IM-07 NEXT-03 FLOW-05 FLOW-06 UX-03".split())
TARGETS = ("Web|桌面|网页|PC", "Android|安卓", "iOS|iPhone|苹果")
CODE = r"(?<![A-Z0-9_])[A-Z][A-Z0-9_]*-\d+(?![A-Z0-9])"
ALIASES = {
    "MC-01": "MEM-01",
    "MC-02": "MEM-01",
    "MC-03": "MEM-02",
    "MC-04": "MEM-04",
    "MC-05": "MEM-03",
    "MC-06": "MEM-03",
    "MC-07": "MEM-06",
    "MC-08": "MEM-07",
    "MC-10": "MEM-08",
    "MC-24": "MEM-05",
    "MC-28": "MEM-10",
}


def normalize_titles(text):
    """Consume a whole catalog title only inside an explicit retest clause."""
    from app.services.eval.care import CATALOG, EXPANSION, TRANSLATIONS

    labels = {c["name"]: c["id"] for c in CATALOG["cases"]}
    labels.update({row[2]: key for key, row in {**EXPANSION, **TRANSLATIONS}.items()})
    for title, key in sorted(labels.items(), key=lambda it: -len(it[0])):
        if title in text:
            text = re.sub(
                r"(复测|回归|执行|验收)\s*[「《]?" + re.escape(title) + r"[」》]?(?=$|[。；;，,、\s])",
                r"\1 " + key,
                text,
            )
    return text


def resolve(text, clients):
    text = normalize_titles(text)
    compact = re.sub(r"\s+", "", text)

    def has(pattern):
        return bool(re.search(pattern, compact, re.I))

    translation = has(r"双向翻译|翻译评测")
    v52 = has(r"288条?|V5\.2")
    v5 = v52 or has(r"256条?|客服(?:系统)?V5|后台V5|V5评测")
    full = v5 or has("完整|全量|全部|V3|全链路|对照基准")
    explicit = set(re.findall(CODE, text.upper()))
    group = has(r"(?<![0-9])(?:剩余)?43条(?:agent)?能力缺口")
    if group and not explicit:
        from app.services.eval.care_routes import RETEST

        explicit.update(RETEST)
    from app.services.eval import care_routes

    focus = bool(explicit and full and has("重点|优先|特别关注|包含")) and not has("仅复测|只复测|只测|仅测")
    if explicit and not focus:
        full = v5 = v52 = False
    inferred = care_routes.infer(compact) if not full else set()
    if explicit and not re.search("以及|另外|同时复测|还要|并复测|再测", compact):
        inferred.clear()
    race = has("跨端竞争稳定性|竞争稳定性|交错复跑|三种时序")
    if race and not explicit and has("复测|执行|验收|回归"):
        inferred.add("MC-19")
    explicit.update(inferred)
    devices = [c for c, pat in zip(CHANNELS[1:], TARGETS, strict=True) if has(pat)]
    if has("四端"):
        devices = list(CHANNELS[1:])
    elif not devices and has("实机|手机|真机"):
        devices = list(CHANNELS[2:])
    plan_only = has("仅生成|只生成|先生成|仅规划|只规划|先列|先给方案|等我|另行确认|另行批准|暂缓执行|只出方案")
    member = has("会员关联|关联会员|会员身份|会员历史|登录会员|会员登录|访客登录|会员绑定|历史合并|换号|账号隔离")
    member = (
        member
        or bool(explicit & (care_routes.MEMBER | {"INB-03", "INB-04", "SEAT-14", "SEAT-13", "SEAT-15", "INB-06"}))
        or v5
        or any(k.startswith(("MEM-", "MC-")) for k in explicit)
        or has("会员跨端|会员头像")
        or bool({"NEXT-05", "LINK-04"} & explicit)
        or ("TR-25" in explicit and any(c in (devices or clients) for c in CHANNELS[2:]))
    )
    omit = has("不含主站|排除主站|不测主站|仅独立|只测独立")
    host = not omit and (full or member or bool(explicit & care_routes.LIVE) or has("主站|悬浮|Konfi|挂件|直播"))
    selected = {code for pat, words in SEMANTICS.items() if has(pat) for code in words.split()}
    if translation and not explicit:
        selected.update(f"TR-{i:02}" for i in range(1, 33))
        selected.discard("CARE-CHAT")
    if inferred or (explicit and not full):
        selected.clear()
    selected.update(explicit)
    if has("多标签|多页退出"):
        selected.add("AUTH-09")
    if has("取消转接.*草稿|取消.*保留草稿"):
        selected.add("UX-04")
    if has("草稿丢失|草稿保留") and "UX-04" not in selected:
        selected.add("DESK-05")
    if has("受控专项") and not explicit:
        selected.update(FAULT | PAIR)
    if has("会员头像"):
        selected.add("MEM-03")
    conflict = has(CONFLICT) or has("原生|native|App内") or (member and omit)
    invalid = has(ENV)
    if has("坐席退出|工作台退出|退出登录") and has("标签|窗口|旧正文"):
        selected.add("AUTH-09")
    if has("归档") and has("排队|转人工"):
        selected.add("WAIT-07")
    if has("双向") and has("不得重复|不能重复|不重复"):
        selected.add("MSG-06")
    negative = re.sub("不能再显示原消息|不得显示旧正文|不得重复|不重复|不能重复|不得丢失", "", compact)
    negative = re.sub(r"取消转接|取消登记|(?:只测|仅测)(?=Android|安卓|iOS|iPhone|苹果|Web)", "", negative, flags=re.I)
    negative = re.sub(r"(?:仅|只)复测(?=[A-Za-z]+-\d+)", "复测", negative)
    denied = (
        plan_only
        or invalid
        or conflict
        or bool(re.search(READ_ONLY, negative, re.I))
        or bool(re.search(DENY, negative))
        or bool(re.search("不(?!含主站|丢失)|仅(?!有)|否定|禁止", negative))
        or re.search(
            r"取消|暂不|先不|不允许|不得进行|不要|不能发|仅做|仅查|不含.*(?:人工|接手|排队)|否认|不需要|暂时不|禁用|只检查|不再|不应(?:发|转|接)|无需|不含会员|只验证|不进行|暂停|禁止|跳过|never|don.t|no(?:send|write)",
            negative,
            re.I,
        )
        is not None
    )
    request = has("转人工|人工接待|双向|接手|排队|收发|申请人工") or (v52 and has("验收|复测|回归|执行"))
    request = request or bool(explicit and has("复测|执行|验收|回归")) or has("复测.*草稿丢失")
    from app.services.eval.care import CATALOG, EXPANSION, PROTOCOL, TRANSLATIONS

    known = {c["id"] for c in CATALOG["cases"] if c["scope_v3"]} | set(EXPANSION) | set(MEMBER) | set(TRANSLATIONS)
    known.update({"CARE-UI", "CARE-HOST", "CARE-E2E", *("CARE-" + k.upper() for k in PROTOCOL)})
    denied = denied or bool(explicit - known) or bool(set(devices) - set(clients))
    smoke = request and not denied
    selected.update(ALIASES[k] for k in explicit if k in ALIASES)
    extended = smoke and (has("受控专项|对照基准|多角色|双访客") or bool(selected - {"CARE-CHAT", "AUTH-09"}))
    controlled = smoke and (
        has("受控专项")
        or bool(
            explicit
            & (
                PAIR
                | FAULT
                | {
                    "LINK-01",
                    "LINK-06",
                    "HOST-02",
                    "UX-02",
                    "MC-15",
                    "MC-18",
                    "CHAT-02",
                    "KPI-08",
                    "SEAT-07",
                    "SEAT-17",
                }
            )
        )
    )
    requested_mobile = has("Android|安卓|iOS|苹果|四端|实机|手机") or (
        any(c in CHANNELS[2:] for c in clients) and len(clients) < 4
    )
    from app.services.eval.care_contract import SPECIAL

    standalone = (
        not full
        and bool(explicit)
        and all(
            k in {"HOST-04", "LINK-05", "NEXT-05", "UX-02"}
            or k in EXPANSION
            or k in TRANSLATIONS
            or k in care_routes.REPLAY
            or k in {"NEXT-01", "NEXT-02", "NEXT-06", "NEXT-04", "NEXT-08", "FLOW-10", "FLOW-07", "OPEN-06"}
            for k in explicit
        )
    )
    from app.services.eval.care_matrix import ROUTED

    plan_gap = standalone and not bool(explicit & ((ROUTED | care_routes.LIVE) - {"NEXT-10", "ACC-14"}))
    isolated = (
        standalone
        or (translation and not full)
        or (
            bool(explicit)
            and not full
            and not has("双向|多角色|双访客|消息|收发|重连")
            and all(
                k in SPECIAL
                or k in PAIR
                or k.startswith(("MEM-", "MC-", "RBA-", "SEAT-"))
                or k in {"NEXT-01", "NEXT-02", "OPEN-06", "OPEN-07", "VIEW-03", "VIEW-04"}
                for k in explicit
            )
        )
    )

    draft_only = not full and "DESK-05" in selected and selected <= ({"DESK-05"} | PAIR | SPECIAL.keys())

    def remainder(clause):
        # Only remove a fully bound phrase. Keep any unknown qualifiers for review.
        for case in inferred:
            pattern = care_routes.INTENTS.get(case)
            if pattern and re.fullmatch(r"(?:复测|回归|执行|验收)\s*" + pattern, clause.strip(), re.I):
                return False
        clause = re.sub(CODE, "", clause.upper(), flags=re.I)
        clause = re.sub(r"\s+", "", clause)
        clause = re.sub(
            r"(?:剩余)?43条(?:AGENT)?能力缺口|(?:跨端)?竞争稳定性|交错复跑|三种时序|(?:只测|仅测)(?=Android|安卓|iOS|Web)|取消转接后草稿保留|会员头像|会员跨端|双向翻译|翻译评测|288条?|256条?|V5\.2|V5|评测计划|跨端|重点|优先|特别关注",
            "",
            clause,
            flags=re.I,
        )
        return clause and not re.fullmatch(SCOPE, clause, re.I)

    return dict(
        gap_suite=group and explicit == care_routes.RETEST,
        race_repeats=race and "MC-19" in selected,
        full=full,
        focus=sorted(explicit) if focus else [],
        inferred=sorted(inferred),
        v5=v5,
        v52=v52,
        plan_gap=plan_gap,
        standalone=(standalone or (translation and not full and not explicit))
        and not (group and explicit == care_routes.RETEST and has("四端|接口|API") and "api" in clients),
        explicit=sorted(explicit),
        draft_only=draft_only,
        devices=devices,
        plan_only=plan_only,
        member=member,
        host=host,
        omit=omit,
        selected=sorted(selected),
        conflict=conflict,
        invalid=invalid,
        denied=denied,
        smoke=smoke,
        extended=extended,
        request=request,
        exchange=smoke and not isolated and (extended or has("双向|收发|重连|消息|多角色") or requested_mobile),
        mobile=requested_mobile,
        resume=smoke and has("允许沿用空闲测试访客复测"),
        controlled=controlled,
        member_write=member
        and smoke
        and (
            has("会员关联|会员登录|登录会员|切换账号|换号|会员跨端")
            or bool(set(MEMBER) & selected)
            or bool(explicit & (care_routes.MEMBER | {"INB-03", "INB-04", "SEAT-14", "SEAT-13", "SEAT-15", "INB-06"}))
            or bool({"NEXT-05", "LINK-04", "TR-25"} & explicit)
            or any(k.startswith("MC-") for k in explicit)
        ),
        extra=[c for c in clauses(text) if remainder(c)],
    )


def gap(client, category, reason):
    from app.services.eval.care import result
    from app.services.eval.evidence import check

    return {**result(client, [check("未取得完整观测", None, True)], reason=reason), "gap": category}


def classify(row, category="CAPABILITY_GAP"):
    if row["outcome"] == "BLOCKED" or any(a["status"] == "BLOCKED" for a in row["assertions"]):
        row.setdefault("gap", category)
    return row
